import hashlib
import json
from copy import deepcopy

import pytest

from app.analysis import schema

pytestmark = pytest.mark.unit


def column(name, position, default=None):
    return {"name": name, "position": position, "type": "text", "nullable": True,
            "default": default, "identity": None, "generated": None}


@pytest.fixture
def manifest():
    return {
        "manifest_version": 1, "postgres_major": 16, "collected_at": "2026-12-05T09:00:00Z",
        "schemas": [
            {"name": "other", "tables": [
                {"name": "Users", "columns": [], "constraints": [], "indexes": []},
            ]},
            {"name": "PublicCase", "tables": [
                {"name": "Users", "columns": [column("Last", 3), column("Émail", 1, "'x'::text")],
                 "constraints": [
                     {"name": "z_check", "kind": "c", "definition": "CHECK (true)",
                      "validated": True},
                     {"name": "a_unique", "kind": "u", "definition": 'UNIQUE ("Émail", "Last")',
                      "validated": True},
                 ], "indexes": [
                     {"name": "z_idx", "definition": 'CREATE INDEX z_idx ON "Users" ("Last")',
                      "unique": False, "primary": False, "valid": True},
                     {"name": "a_idx", "definition": 'CREATE INDEX a_idx ON "Users" ("Émail")',
                      "unique": False, "primary": False, "valid": True},
                 ]},
                {"name": "Alpha", "columns": [], "constraints": [], "indexes": []},
            ]},
        ],
        "unsupported_features": [
            {"schema": "other", "relation": None, "name": "extension_example", "kind": "extension"},
            {"schema": "PublicCase", "relation": "Directory", "name": "Directory", "kind": "view"},
        ],
    }


def canonical(value):
    return schema.canonicalize_manifest(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def test_empty_schema_uses_stable_version_one_bytes():
    result = canonical({
        "postgres_major": 16, "manifest_version": 1, "unsupported_features": [],
        "schemas": [{"tables": [], "name": "public"}],
    })
    assert result.canonical_bytes == (
        b'{"manifest_version":1,"postgres_major":16,"schemas":[{"name":"public","tables":[]}],'
        b'"unsupported_features":[]}'
    )


def test_representation_order_and_collection_time_have_no_effect(manifest):
    equivalent = deepcopy(manifest)
    equivalent["collected_at"] = "2027-01-01T09:00:00Z"
    equivalent["schemas"].reverse()
    equivalent["unsupported_features"].reverse()
    equivalent["schemas"][0]["tables"].reverse()
    table = equivalent["schemas"][0]["tables"][1]
    for field in ("columns", "constraints", "indexes"):
        table[field].reverse()

    result = canonical(manifest)
    different_json = json.dumps(equivalent, indent=4, sort_keys=True).encode("utf-8")
    assert schema.canonicalize_manifest(different_json) == result
    assert schema.canonicalize_manifest(result.canonical_bytes) == result
    assert result.sha256 == hashlib.sha256(result.canonical_bytes).hexdigest()
    assert "Émail".encode() in result.canonical_bytes
    doc = json.loads(result.canonical_bytes)
    assert "collected_at" not in doc
    assert [item["name"] for item in doc["schemas"]] == ["PublicCase", "other"]
    tables = doc["schemas"][0]["tables"]
    assert [item["name"] for item in tables] == ["Alpha", "Users"]
    assert [(item["name"], item["position"]) for item in tables[1]["columns"]] == [
        ("Émail", 1), ("Last", 3),
    ]
    assert doc["schemas"][1]["tables"][0]["name"] == "Users"


@pytest.mark.parametrize("change", ["default", "constraint", "position", "schema", "case", "index"])
def test_structural_changes_get_distinct_hashes(manifest, change):
    original = canonical(manifest)
    table = manifest["schemas"][1]["tables"][0]
    match change:
        case "default":
            table["columns"][1]["default"] = "'y'::text"
        case "constraint":
            table["constraints"][0]["definition"] = "CHECK (false)"
        case "position":
            table["columns"][0]["position"], table["columns"][1]["position"] = 1, 3
        case "schema":
            manifest["schemas"][0]["name"] = "second"
            manifest["unsupported_features"][0]["schema"] = "second"
        case "case":
            table["name"] = "users"
        case "index":
            table["indexes"][0]["valid"] = False
    assert canonical(manifest).sha256 != original.sha256


def test_composite_constraint_column_order_changes_hash(manifest):
    baseline = canonical(manifest)
    composite = manifest["schemas"][1]["tables"][0]["constraints"][1]
    composite["definition"] = 'UNIQUE ("Last", "Émail")'
    assert canonical(manifest).sha256 != baseline.sha256


@pytest.mark.parametrize(("field", "value", "expected"), [
    ("manifest_version", 2, "manifest version"),
    ("postgres_major", 17, "PostgreSQL major version 16"),
    ("postgres_major", "16", "invalid or oversized fields"),
    ("manifest_version", True, "invalid or oversized fields"),
    ("schemas", [], "invalid or oversized fields"),
])
def test_versions_and_manifest_shape_are_validated(manifest, field, value, expected):
    manifest[field] = value
    with pytest.raises(schema.ManifestError, match=expected):
        canonical(manifest)


def test_rejects_byte_and_collection_limits(manifest):
    with pytest.raises(schema.ManifestError, match="byte limit"):
        schema.canonicalize_manifest(b" " * (schema.MAX_MANIFEST_BYTES + 1))
    with pytest.raises(schema.ManifestError, match="invalid or oversized fields"):
        canonical(manifest | {"schemas": [{"name": f"s{i}", "tables": []}
                                          for i in range(schema.MAX_SCHEMAS + 1)]})
    tables = [{"name": f"t{i}", "columns": [], "constraints": [], "indexes": []}
              for i in range(schema.MAX_TABLES)]
    manifest["schemas"][0]["tables"] = tables
    with pytest.raises(schema.ManifestError, match="too many tables"):
        canonical(manifest)


def test_rejects_duplicate_properties_and_column_positions(manifest):
    with pytest.raises(schema.ManifestError, match="Duplicate JSON property"):
        schema.canonicalize_manifest(b'{"postgres_major":16,"postgres_major":17}')
    with pytest.raises(schema.ManifestError, match="valid UTF-8 JSON"):
        schema.canonicalize_manifest(b"\xff")
    manifest["schemas"][1]["tables"][0]["columns"][0]["position"] = 1
    with pytest.raises(schema.ManifestError, match="Duplicate column position"):
        canonical(manifest)


def test_rejects_invalid_identifiers_and_out_of_scope_features(manifest):
    manifest["schemas"][0]["tables"][0]["name"] = "é" * 32
    with pytest.raises(schema.ManifestError, match="invalid or oversized fields"):
        canonical(manifest)
    manifest["schemas"][0]["tables"][0]["name"] = "Users"
    manifest["unsupported_features"][0]["schema"] = "missing"
    with pytest.raises(schema.ManifestError, match="outside the manifest schema scope"):
        canonical(manifest)
