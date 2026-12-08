"""Check JSON documents against the saved OpenAPI contract.

Covers the subset FastAPI emits for our response models: $ref, type, enum, const,
properties, required, items and anyOf/oneOf. Objects must not carry undeclared keys.
"""

import json
from pathlib import Path
from typing import Any

OPENAPI = Path(__file__).parents[1] / "openapi.json"
_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool, "null": type(None),
    "integer": int, "number": (int, float),
}


def load_openapi() -> dict:
    return json.loads(OPENAPI.read_text(encoding="utf-8"))


def schema_errors(value: Any, schema: dict, spec: dict, path: str = "$") -> list[str]:
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return schema_errors(value, spec["components"]["schemas"][name], spec, path)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            options = [schema_errors(value, option, spec, path) for option in schema[key]]
            if all(options):
                return [f"{path}: matches no {key} option: {min(options, key=len)}"]
            return []
    errors = []
    expected = schema.get("type")
    if expected is not None:
        kinds = _TYPES[expected]
        if isinstance(value, bool) and expected in ("integer", "number"):
            return [f"{path}: expected {expected}"]
        if not isinstance(value, kinds):
            return [f"{path}: expected {expected}, got {type(value).__name__}"]
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected constant {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict) and "properties" in schema:
        properties = schema["properties"]
        errors += [f"{path}: undeclared key {key!r}" for key in value if key not in properties]
        errors += [
            f"{path}: missing required {key!r}"
            for key in schema.get("required", ()) if key not in value
        ]
        for key, item in value.items():
            if key in properties:
                errors += schema_errors(item, properties[key], spec, f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            errors += schema_errors(item, schema["items"], spec, f"{path}[{index}]")
    return errors


def response_schema(spec: dict, path: str, method: str = "get") -> dict:
    content = spec["paths"][path][method]["responses"]["200"]["content"]
    return content["application/json"]["schema"]
