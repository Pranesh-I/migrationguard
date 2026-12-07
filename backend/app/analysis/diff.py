"""Compare validated PostgreSQL schema manifests without executing migration SQL."""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

ObjectType = Literal["schema", "table", "column", "constraint", "index", "unsupported_feature"]
Operation = Literal["added", "removed", "changed", "renamed"]


@dataclass(frozen=True)
class RenameIntent:
    schema: str
    table: str
    new_name: str
    column: str | None = None


@dataclass(frozen=True)
class SchemaChange:
    schema: str
    table: str | None
    object_type: ObjectType
    name: str
    operation: Operation
    before: dict | None = None
    after: dict | None = None
    changed_fields: tuple[str, ...] = ()


def _named(items: Iterable[dict]) -> dict[str, dict]:
    return {item["name"]: item for item in items}


def _same_column(before: dict, after: dict) -> bool:
    return all(before[key] == after[key] for key in before if key != "name")


def _same_table_columns(before: dict, after: dict) -> bool:
    return _named(before["columns"]) == _named(after["columns"])


def _renamed_pairs(before, after, intents, matches):
    """Accept only unambiguous removed-to-added evidence from explicit intent."""
    candidates = set(intents)
    sources = Counter(source for source, _ in candidates)
    destinations = Counter(destination for _, destination in candidates)
    return {
        source: destination
        for source, destination in candidates
        if sources[source] == destinations[destination] == 1
        and source in before and source not in after
        and destination in after and destination not in before
        and matches(before[source], after[destination])
    }


def _object_changes(
    schema: str, table: str | None, object_type: ObjectType, before: dict, after: dict,
    renames: dict[str, str] | None = None,
) -> Iterator[SchemaChange]:
    renames = renames or {}
    destinations = set(renames.values())
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if key in renames:
            yield SchemaChange(schema, table, object_type, old["name"], "renamed",
                               old, after[renames[key]], ("name",))
        elif key not in destinations and old is None:
            yield SchemaChange(schema, table, object_type, new["name"], "added", after=new)
        elif new is None:
            yield SchemaChange(schema, table, object_type, old["name"], "removed", before=old)
        elif old is not None and new != old:
            fields = tuple(sorted(field for field in old.keys() | new.keys()
                                  if old.get(field) != new.get(field)))
            yield SchemaChange(schema, table, object_type, old["name"], "changed", old, new, fields)


def _table_changes(schema: str, old_schema: dict, new_schema: dict, intents):
    before, after = _named(old_schema["tables"]), _named(new_schema["tables"])
    renamed = _renamed_pairs(
        before, after, ((item.table, item.new_name) for item in intents if item.column is None),
        _same_table_columns,
    )
    destinations = set(renamed.values())
    for name in sorted(before.keys() | after.keys()):
        if name in destinations:
            continue
        old, new = before.get(name), after.get(renamed.get(name, name))
        if old is None:
            yield SchemaChange(schema, name, "table", name, "added", after=new)
        elif new is None:
            yield SchemaChange(schema, name, "table", name, "removed", before=old)
        else:
            if name in renamed:
                yield SchemaChange(schema, name, "table", name, "renamed", old, new, ("name",))
            old_cols, new_cols = _named(old["columns"]), _named(new["columns"])
            column_renames = _renamed_pairs(
                old_cols, new_cols,
                ((item.column, item.new_name) for item in intents
                 if item.table == name and item.column is not None),
                _same_column,
            )
            yield from _object_changes(schema, name, "column", old_cols, new_cols, column_renames)
            yield from _object_changes(schema, name, "constraint", _named(old["constraints"]),
                                       _named(new["constraints"]))
            yield from _object_changes(schema, name, "index", _named(old["indexes"]),
                                       _named(new["indexes"]))


def compare_manifests(
    baseline: dict, candidate: dict, *, renames: Iterable[RenameIntent] = (),
) -> list[SchemaChange]:
    """Return stable changes keyed by exact schema and catalog identifiers."""
    intents = tuple(renames)
    before, after = _named(baseline["schemas"]), _named(candidate["schemas"])
    changes = []
    for name in sorted(before.keys() | after.keys()):
        if name not in before:
            changes.append(SchemaChange(name, None, "schema", name, "added", after=after[name]))
        elif name not in after:
            changes.append(SchemaChange(name, None, "schema", name, "removed", before=before[name]))
        else:
            changes.extend(_table_changes(name, before[name], after[name],
                                          tuple(item for item in intents if item.schema == name)))

    def features(manifest):
        return {(row["schema"], row["relation"] or "", row["kind"], row["name"]): row
                for row in manifest["unsupported_features"]}

    old_features, new_features = features(baseline), features(candidate)
    for key in sorted(old_features.keys() ^ new_features.keys()):
        old, new = old_features.get(key), new_features.get(key)
        name, table, _, feature = key
        changes.append(SchemaChange(name, table or None, "unsupported_feature", feature,
                                    "removed" if old else "added", old, new))
    return changes
