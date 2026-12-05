import contextlib
import io
import json
import os
import tempfile
import unittest
from openapi_breaking_diff_guard import OpenApiBreakingDiffGuard
from openapi_breaking_diff_guard.cli import main


class TestOpenApiBreakingDiffGuard(unittest.TestCase):
    def test_endpoint_removal_is_breaking(self):
        old_s = {"paths": {"/items": {"get": {"responses": {"200": {"description": "ok"}}}}}}
        new_s = {"paths": {}}
        rep = OpenApiBreakingDiffGuard().compare(old_s, new_s)
        self.assertFalse(rep.compatible)
        self.assertEqual(rep.changes[0].rule_id, "ENDPOINT_PATH_REMOVED")

    def test_newly_required_request_field_and_enum_narrowing(self):
        old_s = {
            "paths": {
                "/run": {
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["a"],
                                        "properties": {
                                            "a": {"type": "string"},
                                            "b": {"type": "string"},
                                            "tier": {"type": "string", "enum": ["free", "pro"]},
                                        },
                                    }
                                }
                            },
                        }
                    }
                }
            }
        }
        new_s = {
            "paths": {
                "/run": {
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["a", "b"],
                                        "properties": {
                                            "a": {"type": "string"},
                                            "b": {"type": "string"},
                                            "tier": {"type": "string", "enum": ["pro"]},
                                        },
                                    }
                                }
                            },
                        }
                    }
                }
            }
        }
        rep = OpenApiBreakingDiffGuard().compare(old_s, new_s)
        rules = {c.rule_id for c in rep.changes}
        self.assertIn("REQUEST_FIELD_REQUIRED", rules)
        self.assertIn("REQUEST_ENUM_NARROWED", rules)

    def test_response_property_added_is_safe_but_removed_is_breaking(self):
        def spec(props):
            return {
                "paths": {
                    "/u": {
                        "get": {
                            "responses": {
                                "200": {
                                    "content": {
                                        "application/json": {
                                            "schema": {"type": "object", "properties": props}
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

        rep_add = OpenApiBreakingDiffGuard().compare(
            spec({"id": {"type": "string"}}),
            spec({"id": {"type": "string"}, "email": {"type": "string"}}),
        )
        self.assertTrue(rep_add.compatible)
        self.assertEqual(rep_add.non_breaking_count, 1)

        rep_rem = OpenApiBreakingDiffGuard().compare(
            spec({"id": {"type": "string"}, "email": {"type": "string"}}),
            spec({"id": {"type": "string"}}),
        )
        self.assertFalse(rep_rem.compatible)
        self.assertEqual(rep_rem.changes[0].rule_id, "RESPONSE_PROPERTY_REMOVED")

    def test_allof_and_cyclic_ref_resolution(self):
        old_s = {
            "paths": {"/n": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Node"}}}}}}}},
            "components": {
                "schemas": {
                    "Base": {"type": "object", "properties": {"id": {"type": "integer"}}},
                    "Node": {"allOf": [{"$ref": "#/components/schemas/Base"}], "properties": {"next": {"$ref": "#/components/schemas/Node"}}},
                }
            },
        }
        new_s = {
            "paths": {"/n": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Node"}}}}}}}},
            "components": {
                "schemas": {
                    "Base": {"type": "object", "properties": {"id": {"type": "string"}}},
                    "Node": {"allOf": [{"$ref": "#/components/schemas/Base"}], "properties": {"next": {"$ref": "#/components/schemas/Node"}}},
                }
            },
        }
        rep = OpenApiBreakingDiffGuard().compare(old_s, new_s)
        self.assertFalse(rep.compatible)
        self.assertEqual(rep.changes[0].rule_id, "SCHEMA_TYPE_CHANGED")

    def test_parameter_required_escalation_caught(self):
        old_s = {"paths": {"/s": {"get": {"parameters": [{"name": "q", "in": "query", "required": False, "schema": {"type": "string"}}]}}}}
        new_s = {"paths": {"/s": {"get": {"parameters": [{"name": "q", "in": "query", "required": True, "schema": {"type": "string"}}]}}}}
        rep = OpenApiBreakingDiffGuard().compare(old_s, new_s)
        self.assertFalse(rep.compatible)
        self.assertEqual(rep.changes[0].rule_id, "PARAM_BECAME_REQUIRED")

    def test_cli_default_and_file_inputs(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main([])
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(buf.getvalue())["breaking_count"], 2)

        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "v1.json")
            p2 = os.path.join(tmp, "v2.json")
            spec = {"paths": {"/health": {"get": {"responses": {"200": {"description": "ok"}}}}}}
            for p in (p1, p2):
                with open(p, "w", encoding="utf-8") as fh:
                    json.dump(spec, fh)
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = main(["--old", p1, "--new", p2])
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(buf2.getvalue())["compatible"])
