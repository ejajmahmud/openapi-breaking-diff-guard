"""Core OpenAPI 3.x structural comparator for breaking API change detection."""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple


_HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


@dataclass
class SchemaChange:
    severity: str  # BREAKING, WARNING, NON_BREAKING
    rule_id: str
    location: str
    message: str
    old_value: Any = None
    new_value: Any = None


@dataclass
class OpenApiDiffReport:
    compatible: bool
    breaking_count: int
    warning_count: int
    non_breaking_count: int
    changes: List[SchemaChange] = field(default_factory=list)


def _resolve_ref(
    obj: Any,
    root: Dict[str, Any],
    visited: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Resolves internal JSON Pointer $refs and merges top-level allOf safely."""
    if not isinstance(obj, dict):
        return {}
    seen = set(visited or set())
    curr = obj
    while isinstance(curr, dict) and "$ref" in curr:
        ref = curr["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/") or ref in seen:
            break
        seen.add(ref)
        parts = ref[2:].split("/")
        target: Any = root
        for part in parts:
            key = part.replace("~1", "/").replace("~0", "~")
            if isinstance(target, dict) and key in target:
                target = target[key]
            else:
                target = {}
                break
        if isinstance(target, dict):
            merged = dict(target)
            for k, v in curr.items():
                if k != "$ref":
                    merged.setdefault(k, v)
            curr = merged
        else:
            break

    if "allOf" in curr and isinstance(curr["allOf"], list):
        combined: Dict[str, Any] = {k: v for k, v in curr.items() if k != "allOf"}
        props: Dict[str, Any] = dict(combined.get("properties", {}))
        req: Set[str] = set(combined.get("required", []))
        for sub in curr["allOf"]:
            resolved_sub = _resolve_ref(sub, root, seen)
            if "type" in resolved_sub and "type" not in combined:
                combined["type"] = resolved_sub["type"]
            if isinstance(resolved_sub.get("properties"), dict):
                props.update(resolved_sub["properties"])
            if isinstance(resolved_sub.get("required"), list):
                req.update(resolved_sub["required"])
        if props:
            combined["properties"] = props
        if req:
            combined["required"] = sorted(req)
        return combined

    return curr


def _effective_type(schema: Dict[str, Any]) -> Optional[str]:
    t = schema.get("type")
    if isinstance(t, str):
        return t
    if "properties" in schema:
        return "object"
    if "items" in schema:
        return "array"
    return None


class OpenApiBreakingDiffGuard:
    """Compares two OpenAPI 3.x specification dicts for breaking contract changes."""

    def __init__(self, strict_response_enums: bool = True) -> None:
        self.strict_response_enums = strict_response_enums

    def _compare_schemas(
        self,
        old_raw: Dict[str, Any],
        new_raw: Dict[str, Any],
        old_root: Dict[str, Any],
        new_root: Dict[str, Any],
        location: str,
        direction: str,  # "request" or "response"
        changes: List[SchemaChange],
        depth: int = 0,
    ) -> None:
        if depth > 16:
            return
        old_s = _resolve_ref(old_raw, old_root)
        new_s = _resolve_ref(new_raw, new_root)

        old_type = _effective_type(old_s)
        new_type = _effective_type(new_s)
        if old_type and new_type and old_type != new_type:
            # integer -> number widening is safe in response? Only if direction == request is widening safe; in response integer->number may break typed clients
            is_safe_widening = direction == "request" and old_type == "integer" and new_type == "number"
            changes.append(
                SchemaChange(
                    severity="NON_BREAKING" if is_safe_widening else "BREAKING",
                    rule_id="SCHEMA_TYPE_CHANGED",
                    location=location,
                    message=f"Type changed from {old_type!r} to {new_type!r} in {direction}",
                    old_value=old_type,
                    new_value=new_type,
                )
            )
            return

        # Enum checks
        old_enum = old_s.get("enum")
        new_enum = new_s.get("enum")
        if isinstance(old_enum, list) and isinstance(new_enum, list):
            removed_vals = [v for v in old_enum if v not in new_enum]
            added_vals = [v for v in new_enum if v not in old_enum]
            if removed_vals and direction == "request":
                changes.append(
                    SchemaChange(
                        "BREAKING",
                        "REQUEST_ENUM_NARROWED",
                        location,
                        f"Removed accepted request enum values: {removed_vals}",
                        old_enum,
                        new_enum,
                    )
                )
            if added_vals and direction == "response":
                sev = "BREAKING" if self.strict_response_enums else "WARNING"
                changes.append(
                    SchemaChange(
                        sev,
                        "RESPONSE_ENUM_WIDENED",
                        location,
                        f"Added new response enum values that strict clients may reject: {added_vals}",
                        old_enum,
                        new_enum,
                    )
                )
        elif old_enum is None and isinstance(new_enum, list) and direction == "request":
            changes.append(
                SchemaChange(
                    "BREAKING",
                    "REQUEST_ENUM_RESTRICTED",
                    location,
                    f"Added enum constraint to previously open request schema: {new_enum}",
                    None,
                    new_enum,
                )
            )

        # Numeric / length constraint tightening for requests
        if direction == "request":
            for key, op in (("minLength", "gt"), ("minimum", "gt"), ("minItems", "gt")):
                if key in new_s and isinstance(new_s[key], (int, float)):
                    old_v = old_s.get(key)
                    if old_v is None or new_s[key] > old_v:
                        changes.append(
                            SchemaChange("BREAKING", "CONSTRAINT_TIGHTENED", f"{location}.{key}", f"{key} tightened from {old_v} to {new_s[key]}", old_v, new_s[key])
                        )
            for key in ("maxLength", "maximum", "maxItems"):
                if key in new_s and isinstance(new_s[key], (int, float)):
                    old_v = old_s.get(key)
                    if old_v is None or new_s[key] < old_v:
                        changes.append(
                            SchemaChange("BREAKING", "CONSTRAINT_TIGHTENED", f"{location}.{key}", f"{key} tightened from {old_v} to {new_s[key]}", old_v, new_s[key])
                        )

        # Object properties & required fields
        old_props = old_s.get("properties", {}) if isinstance(old_s.get("properties"), dict) else {}
        new_props = new_s.get("properties", {}) if isinstance(new_s.get("properties"), dict) else {}
        old_req = set(old_s.get("required", []) or [])
        new_req = set(new_s.get("required", []) or [])

        if direction == "request":
            newly_required = sorted(new_req - old_req)
            for field_name in newly_required:
                changes.append(
                    SchemaChange(
                        "BREAKING",
                        "REQUEST_FIELD_REQUIRED",
                        f"{location}.properties.{field_name}",
                        f"Request field {field_name!r} became required",
                        False,
                        True,
                    )
                )
            removed_props = sorted(set(old_props) - set(new_props))
            if removed_props and new_s.get("additionalProperties") is False:
                for rp in removed_props:
                    changes.append(
                        SchemaChange(
                            "BREAKING",
                            "REQUEST_PROPERTY_REMOVED_STRICT",
                            f"{location}.properties.{rp}",
                            f"Request property {rp!r} removed while additionalProperties is false",
                            rp,
                            None,
                        )
                    )
        else:
            removed_resp_props = sorted(set(old_props) - set(new_props))
            for rp in removed_resp_props:
                changes.append(
                    SchemaChange(
                        "BREAKING",
                        "RESPONSE_PROPERTY_REMOVED",
                        f"{location}.properties.{rp}",
                        f"Response property {rp!r} was removed",
                        rp,
                        None,
                    )
                )
            added_resp_props = sorted(set(new_props) - set(old_props))
            for ap in added_resp_props:
                changes.append(
                    SchemaChange(
                        "NON_BREAKING",
                        "RESPONSE_PROPERTY_ADDED",
                        f"{location}.properties.{ap}",
                        f"Response property {ap!r} was added",
                        None,
                        ap,
                    )
                )

        for shared_prop in sorted(set(old_props) & set(new_props)):
            self._compare_schemas(
                old_props[shared_prop],
                new_props[shared_prop],
                old_root,
                new_root,
                f"{location}.properties.{shared_prop}",
                direction,
                changes,
                depth + 1,
            )

        if "items" in old_s and "items" in new_s:
            self._compare_schemas(
                old_s["items"],
                new_s["items"],
                old_root,
                new_root,
                f"{location}.items",
                direction,
                changes,
                depth + 1,
            )

    def _compare_parameters(
        self,
        old_op: Dict[str, Any],
        new_op: Dict[str, Any],
        old_path_item: Dict[str, Any],
        new_path_item: Dict[str, Any],
        old_root: Dict[str, Any],
        new_root: Dict[str, Any],
        loc: str,
        changes: List[SchemaChange],
    ) -> None:
        def index_params(path_item: Dict[str, Any], op: Dict[str, Any], root: Dict[str, Any]) -> Dict[Tuple[str, str], Dict[str, Any]]:
            out: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for raw in list(path_item.get("parameters", [])) + list(op.get("parameters", [])):
                p = _resolve_ref(raw, root)
                if "name" in p and "in" in p:
                    out[(p["in"], p["name"])] = p
            return out

        old_p = index_params(old_path_item, old_op, old_root)
        new_p = index_params(new_path_item, new_op, new_root)

        for key, np in sorted(new_p.items()):
            if key not in old_p:
                if np.get("required"):
                    changes.append(
                        SchemaChange("BREAKING", "REQUIRED_PARAM_ADDED", f"{loc}.parameters.{key[1]}", f"Added required {key[0]} parameter {key[1]!r}", None, True)
                    )
                else:
                    changes.append(
                        SchemaChange("NON_BREAKING", "OPTIONAL_PARAM_ADDED", f"{loc}.parameters.{key[1]}", f"Added optional {key[0]} parameter {key[1]!r}")
                    )
            else:
                op = old_p[key]
                if not op.get("required") and np.get("required"):
                    changes.append(
                        SchemaChange("BREAKING", "PARAM_BECAME_REQUIRED", f"{loc}.parameters.{key[1]}", f"Parameter {key[1]!r} became required", False, True)
                    )
                if "schema" in op and "schema" in np:
                    self._compare_schemas(op["schema"], np["schema"], old_root, new_root, f"{loc}.parameters.{key[1]}.schema", "request", changes)

    def compare(self, old_spec: Dict[str, Any], new_spec: Dict[str, Any]) -> OpenApiDiffReport:
        """Compares old_spec and new_spec and classifies all detected API contract changes."""
        changes: List[SchemaChange] = []
        old_paths = old_spec.get("paths", {}) or {}
        new_paths = new_spec.get("paths", {}) or {}

        for path in sorted(old_paths):
            if path not in new_paths:
                changes.append(
                    SchemaChange("BREAKING", "ENDPOINT_PATH_REMOVED", f"paths.{path}", f"Path {path!r} was removed", path, None)
                )
                continue
            old_pi = old_paths[path] or {}
            new_pi = new_paths[path] or {}
            for method in _HTTP_METHODS:
                if method in old_pi and method not in new_pi:
                    changes.append(
                        SchemaChange("BREAKING", "ENDPOINT_METHOD_REMOVED", f"paths.{path}.{method}", f"Operation {method.upper()} {path} was removed", method, None)
                    )
                elif method not in old_pi and method in new_pi:
                    changes.append(
                        SchemaChange("NON_BREAKING", "ENDPOINT_METHOD_ADDED", f"paths.{path}.{method}", f"Operation {method.upper()} {path} was added", None, method)
                    )
                elif method in old_pi and method in new_pi:
                    loc = f"paths.{path}.{method}"
                    old_op = old_pi[method]
                    new_op = new_pi[method]
                    self._compare_parameters(old_op, new_op, old_pi, new_pi, old_spec, new_spec, loc, changes)

                    # Request body comparison
                    old_rb = _resolve_ref(old_op.get("requestBody"), old_spec) if old_op.get("requestBody") else {}
                    new_rb = _resolve_ref(new_op.get("requestBody"), new_spec) if new_op.get("requestBody") else {}
                    if new_rb:
                        if not old_rb and new_rb.get("required"):
                            changes.append(SchemaChange("BREAKING", "REQUIRED_BODY_ADDED", f"{loc}.requestBody", "Added required requestBody", False, True))
                        elif old_rb and not old_rb.get("required") and new_rb.get("required"):
                            changes.append(SchemaChange("BREAKING", "REQUEST_BODY_BECAME_REQUIRED", f"{loc}.requestBody", "requestBody became required", False, True))
                        old_content = old_rb.get("content", {})
                        new_content = new_rb.get("content", {})
                        for mt, old_mt_obj in sorted(old_content.items()):
                            if mt not in new_content:
                                changes.append(SchemaChange("BREAKING", "REQUEST_MEDIA_TYPE_REMOVED", f"{loc}.requestBody.{mt}", f"Removed request media type {mt!r}", mt, None))
                            elif "schema" in old_mt_obj and "schema" in new_content[mt]:
                                self._compare_schemas(old_mt_obj["schema"], new_content[mt]["schema"], old_spec, new_spec, f"{loc}.requestBody.{mt}", "request", changes)

                    # Response comparison (2xx success codes)
                    old_resps = old_op.get("responses", {}) or {}
                    new_resps = new_op.get("responses", {}) or {}
                    for code, old_r_raw in sorted(old_resps.items()):
                        if str(code).startswith("2") and code not in new_resps:
                            changes.append(SchemaChange("BREAKING", "SUCCESS_RESPONSE_REMOVED", f"{loc}.responses.{code}", f"Removed {code} response", code, None))
                        elif code in new_resps:
                            old_r = _resolve_ref(old_r_raw, old_spec)
                            new_r = _resolve_ref(new_resps[code], new_spec)
                            old_rc = old_r.get("content", {})
                            new_rc = new_r.get("content", {})
                            for mt, old_mt_obj in sorted(old_rc.items()):
                                if mt in new_rc and "schema" in old_mt_obj and "schema" in new_rc[mt]:
                                    self._compare_schemas(old_mt_obj["schema"], new_rc[mt]["schema"], old_spec, new_spec, f"{loc}.responses.{code}.{mt}", "response", changes)

        for path in sorted(set(new_paths) - set(old_paths)):
            changes.append(SchemaChange("NON_BREAKING", "ENDPOINT_PATH_ADDED", f"paths.{path}", f"Added new path {path!r}", None, path))

        breaking_c = sum(1 for c in changes if c.severity == "BREAKING")
        warn_c = sum(1 for c in changes if c.severity == "WARNING")
        non_breaking_c = sum(1 for c in changes if c.severity == "NON_BREAKING")
        return OpenApiDiffReport(
            compatible=breaking_c == 0,
            breaking_count=breaking_c,
            warning_count=warn_c,
            non_breaking_count=non_breaking_c,
            changes=changes,
        )
