"""Typed migration intent and the projected table/column catalog."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Literal


class OperationKind(StrEnum):
    BEGIN_TRANSACTION = "begin_transaction"
    COMMIT_TRANSACTION = "commit_transaction"
    CREATE_TABLE = "create_table"
    DROP_TABLE = "drop_table"
    RENAME_TABLE = "rename_table"
    ADD_COLUMN = "add_column"
    DROP_COLUMN = "drop_column"
    RENAME_COLUMN = "rename_column"
    ALTER_COLUMN_TYPE = "alter_column_type"
    SET_NOT_NULL = "set_not_null"
    DROP_NOT_NULL = "drop_not_null"
    CREATE_INDEX = "create_index"
    DROP_INDEX = "drop_index"
    ADD_CONSTRAINT = "add_constraint"
    DROP_CONSTRAINT = "drop_constraint"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class StatementLocation:
    path: str
    file_sequence: int
    statement_index: int
    # Zero-based character offsets in the untouched file, [start_offset, end_offset).
    start_offset: int
    end_offset: int


@dataclass(frozen=True, slots=True)
class ObjectKey:
    schema: str | None
    table: str | None
    kind: Literal["table", "column", "index", "constraint", "view"]
    name: str


@dataclass(frozen=True, slots=True)
class ColumnShape:
    name: str
    data_type: str
    nullable: bool
    has_default: bool
    original: ObjectKey | None = None


@dataclass(frozen=True, slots=True)
class TableShape:
    schema: str
    name: str
    columns: tuple[ColumnShape, ...]
    original: ObjectKey | None = None


@dataclass(frozen=True, slots=True)
class Operation:
    """An extracted operation. Applied means applied to the in-memory catalog."""

    kind: OperationKind
    source: StatementLocation
    target: ObjectKey | None = None
    original: ObjectKey | None = None
    original_table: ObjectKey | None = None
    new_name: str | None = None
    data_type: str | None = None
    columns: tuple[ColumnShape, ...] = ()
    has_expression: bool = False
    guarded: bool = False
    table_guarded: bool = False
    status: Literal["applied", "noop", "unknown"] = "unknown"
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MigrationProjection:
    operations: tuple[Operation, ...]
    tables: tuple[TableShape, ...]
    complete: bool


_OPAQUE_RELATIONS = {
    "view", "materialized_view", "foreign_table", "partition", "partitioned_table", "inheritance",
}


class Catalog:
    """Project table and column shapes without mutating or re-fingerprinting the manifest."""

    def __init__(self, baseline: dict, search_path: Sequence[str] | None):
        self.schemas = {schema["name"] for schema in baseline["schemas"]}
        self.search_path = tuple(search_path or ())
        self.opaque = {
            (feature["schema"], feature["relation"])
            for feature in baseline["unsupported_features"]
            if feature["kind"] in _OPAQUE_RELATIONS
        }
        self.indexes = {
            (schema["name"], index["name"]): ObjectKey(
                schema["name"], table["name"], "table", table["name"],
            )
            for schema in baseline["schemas"]
            for table in schema["tables"]
            for index in table["indexes"]
        }
        self.tables = {}
        for schema in baseline["schemas"]:
            for table in schema["tables"]:
                schema_name, table_name = schema["name"], table["name"]
                base = ObjectKey(schema_name, table_name, "table", table_name)
                columns = tuple(
                    ColumnShape(
                        column["name"], column["type"], column["nullable"],
                        column["default"] is not None,
                        ObjectKey(schema_name, table_name, "column", column["name"]),
                    )
                    for column in sorted(table["columns"], key=lambda item: item["position"])
                )
                self.tables[schema_name, table_name] = TableShape(
                    schema_name, table_name, columns, base,
                )

    def _index_exists(self, key: tuple[str | None, str | None]) -> bool:
        owner = self.indexes.get(key)
        return owner is not None and any(table.original == owner for table in self.tables.values())

    def _qualified(self, target: ObjectKey, *, creating: bool) -> tuple[ObjectKey, str | None]:
        if target.schema is not None:
            reason = None if target.schema in self.schemas else "schema_outside_baseline"
            return target, reason
        if not self.search_path:
            return target, "unproven_search_path"
        candidates = self.search_path[:1] if creating else self.search_path
        for schema in candidates:
            key = (schema, target.table)
            if schema not in self.schemas:
                return target, "schema_outside_baseline"
            if key in self.tables or key in self.opaque or self._index_exists(key):
                return replace(target, schema=schema), None
        return replace(target, schema=candidates[0]), None

    def apply(self, operation: Operation) -> Operation:
        target = operation.target
        if target is None or target.table is None:
            return operation
        creating = operation.kind == OperationKind.CREATE_TABLE
        target, qualification_error = self._qualified(target, creating=creating)
        operation = replace(operation, target=target)
        key = (target.schema, target.table)
        table = self.tables.get(key)
        column = None
        original = table.original if table is not None else None
        if table is not None and target.kind == "column":
            column = next((item for item in table.columns if item.name == target.name), None)
            original = column.original if column is not None else None
        operation = replace(
            operation, original=original if target.kind in {"table", "column"} else None,
            original_table=table.original if table is not None else None,
        )
        unknown = operation.reason or qualification_error
        if key in self.opaque or (not creating and self._index_exists(key)):
            unknown = unknown or "unsupported_relation"
        if unknown:
            return replace(operation, reason=unknown)
        if creating:
            if table is not None or self._index_exists(key):
                return _already_exists(operation)
            self.tables[key] = TableShape(target.schema, target.table, operation.columns)
        elif table is None:
            guarded = operation.table_guarded or (
                operation.kind == OperationKind.DROP_TABLE and operation.guarded
            )
            return _missing(operation, "unknown_table", guarded)
        elif operation.kind == OperationKind.DROP_TABLE:
            del self.tables[key]
        elif operation.kind == OperationKind.RENAME_TABLE:
            renamed_key = (target.schema, operation.new_name)
            if (
                renamed_key in self.tables or renamed_key in self.opaque
                or self._index_exists(renamed_key)
            ):
                return _already_exists(operation)
            del self.tables[key]
            self.tables[renamed_key] = replace(table, name=operation.new_name)
        else:
            result = _apply_column(operation, table, column)
            if isinstance(result, Operation):
                return result
            self.tables[key] = result
        return replace(operation, status="applied")


def _missing(operation: Operation, reason: str, guarded: bool) -> Operation:
    return replace(operation, status="noop" if guarded else "unknown", reason=reason)


def _already_exists(operation: Operation) -> Operation:
    return replace(operation, status="noop" if operation.guarded else "unknown",
                   reason="object_already_exists")


def _apply_column(
    operation: Operation, table: TableShape, column: ColumnShape | None,
) -> TableShape | Operation:
    kind = operation.kind
    if kind == OperationKind.ADD_COLUMN:
        if column is not None:
            return _already_exists(operation)
        return replace(table, columns=table.columns + operation.columns)
    if column is None:
        return _missing(operation, "unknown_column", operation.guarded)
    if kind == OperationKind.DROP_COLUMN:
        return replace(table, columns=tuple(item for item in table.columns if item != column))
    if kind == OperationKind.RENAME_COLUMN:
        if any(item.name == operation.new_name for item in table.columns):
            return _already_exists(operation)
        updated = replace(column, name=operation.new_name)
    elif kind == OperationKind.ALTER_COLUMN_TYPE:
        updated = replace(column, data_type=operation.data_type)
    else:
        updated = replace(column, nullable=kind == OperationKind.DROP_NOT_NULL)
    columns = tuple(updated if item == column else item for item in table.columns)
    return replace(table, columns=columns)
