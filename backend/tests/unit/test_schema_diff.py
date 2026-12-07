from copy import deepcopy

import pytest

from app.analysis.diff import RenameIntent, compare_manifests

pytestmark = pytest.mark.unit


def column(name, position, data_type="text"):
    return {"name": name, "position": position, "type": data_type, "nullable": False,
            "default": None, "identity": None, "generated": None}


def manifest(*columns):
    return {"schemas": [{"name": "public", "tables": [{
        "name": "Users", "columns": list(columns), "constraints": [], "indexes": [],
    }]}], "unsupported_features": []}


def test_drops_types_positions_and_named_metadata_are_order_independent():
    baseline = manifest(column("id", 1, "bigint"), column("email", 2), column("status", 3))
    table = baseline["schemas"][0]["tables"][0]
    table["constraints"].append({"name": "users_pkey", "definition": "PRIMARY KEY (id)"})
    table["indexes"].append({"name": "users_status_idx", "definition": "CREATE INDEX ..."})
    candidate = deepcopy(baseline)
    changed_table = candidate["schemas"][0]["tables"][0]
    changed_table["columns"] = [column("status", 2, "integer"), column("id", 1, "bigint")]
    changed_table["constraints"][0]["definition"] = "PRIMARY KEY (id, status)"
    changed_table["indexes"].clear()

    changes = compare_manifests(baseline, candidate)
    assert [(c.name, c.operation, c.changed_fields) for c in changes] == [
        ("email", "removed", ()), ("status", "changed", ("position", "type")),
        ("users_pkey", "changed", ("definition",)), ("users_status_idx", "removed", ()),
    ]
    changed_table["columns"].reverse()
    assert compare_manifests(baseline, candidate) == changes


def test_rename_requires_explicit_unambiguous_matching_intent():
    baseline = manifest(column("email", 2))
    candidate = manifest(column("EmailAddress", 2))
    intent = RenameIntent("public", "Users", "EmailAddress", "email")
    for intents in ((), (RenameIntent("public", "Users", "EmailAddress", "different"),),
                    (intent, RenameIntent("public", "Users", "other", "email"))):
        assert {change.operation for change in compare_manifests(
            baseline, candidate, renames=intents,
        )} == {"added", "removed"}
    rename, = compare_manifests(baseline, candidate, renames=[intent])
    assert (rename.operation, rename.before["name"], rename.after["name"]) == (
        "renamed", "email", "EmailAddress",
    )
    moved = manifest(column("EmailAddress", 3))
    assert {change.operation for change in compare_manifests(
        baseline, moved, renames=[intent],
    )} == {"added", "removed"}


def test_table_rename_and_schema_qualification():
    baseline = manifest(column("id", 1, "bigint"))
    baseline["schemas"].append({"name": "other", "tables": deepcopy(
        baseline["schemas"][0]["tables"],
    )})
    candidate = deepcopy(baseline)
    candidate["schemas"][0]["tables"][0]["name"] = "Accounts"
    candidate["unsupported_features"].append({
        "schema": "other", "relation": "directory", "kind": "view", "name": "directory",
    })
    changes = compare_manifests(baseline, candidate, renames=[
        RenameIntent("public", "Users", "Accounts"),
    ])
    assert [(c.schema, c.name, c.object_type, c.operation) for c in changes] == [
        ("public", "Users", "table", "renamed"),
        ("other", "directory", "unsupported_feature", "added"),
    ]
    assert compare_manifests(baseline, baseline) == []
