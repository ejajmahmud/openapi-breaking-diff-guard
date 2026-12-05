"""CLI for OpenAPI Breaking Diff Guard."""
import argparse
import json
from typing import List, Optional
from .core import OpenApiBreakingDiffGuard


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Detect breaking changes between two OpenAPI 3.x JSON specs")
    parser.add_argument("--old", help="Path to baseline OpenAPI JSON file")
    parser.add_argument("--new", help="Path to candidate OpenAPI JSON file")
    parser.add_argument("--allow-response-enum-add", action="store_true", help="Treat added response enum values as WARNING")
    args = parser.parse_args(argv)

    if args.old and args.new:
        with open(args.old, "r", encoding="utf-8") as fo:
            old_spec = json.load(fo)
        with open(args.new, "r", encoding="utf-8") as fn:
            new_spec = json.load(fn)
    else:
        old_spec = {
            "openapi": "3.0.3",
            "paths": {
                "/v1/jobs": {
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/CreateJob"}
                                }
                            },
                        },
                        "responses": {"201": {"description": "created"}},
                    }
                }
            },
            "components": {
                "schemas": {
                    "CreateJob": {
                        "type": "object",
                        "required": ["name"],
                        "properties": {
                            "name": {"type": "string"},
                            "mode": {"type": "string", "enum": ["fast", "deep"]},
                        },
                    }
                }
            },
        }
        new_spec = {
            "openapi": "3.0.3",
            "paths": {
                "/v1/jobs": {
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/CreateJob"}
                                }
                            },
                        },
                        "responses": {"201": {"description": "created"}},
                    }
                }
            },
            "components": {
                "schemas": {
                    "CreateJob": {
                        "type": "object",
                        "required": ["name", "owner_id"],
                        "properties": {
                            "name": {"type": "string"},
                            "owner_id": {"type": "string"},
                            "mode": {"type": "string", "enum": ["fast"]},
                        },
                    }
                }
            },
        }

    guard = OpenApiBreakingDiffGuard(strict_response_enums=not args.allow_response_enum_add)
    report = guard.compare(old_spec, new_spec)
    print(json.dumps({
        "compatible": report.compatible,
        "breaking_count": report.breaking_count,
        "warning_count": report.warning_count,
        "non_breaking_count": report.non_breaking_count,
        "changes": [
            {
                "severity": c.severity,
                "rule_id": c.rule_id,
                "location": c.location,
                "message": c.message,
            }
            for c in report.changes
        ],
    }, indent=2))
    return 0 if report.compatible else 1


if __name__ == "__main__":
    raise SystemExit(main())
