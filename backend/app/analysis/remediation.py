"""Suggested migration steps for each extracted PostgreSQL operation."""

from app.analysis.operations import ObjectKey, Operation, OperationKind


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _label(key: ObjectKey | None) -> str:
    if key is None:
        return "the affected object"
    parts = (key.schema, key.table) if key.kind == "table" else (key.schema, key.table, key.name)
    return ".".join(_quote(part) for part in parts if part is not None)


def remediation_for(operation: Operation, *, shape_dependency: bool = False) -> tuple[str, ...]:
    kind = operation.kind
    name = _label(operation.target)
    if kind in {
        OperationKind.RENAME_TABLE, OperationKind.RENAME_COLUMN, OperationKind.ALTER_COLUMN_TYPE,
    }:
        replacement = (
            f"Add the replacement {_quote(operation.new_name)} alongside {name}."
            if operation.new_name else f"Add a compatible shadow column alongside {name}."
        )
        return (
            replacement,
            "Keep both representations available and write to both while old versions are live.",
            "Backfill in bounded batches and validate completeness and consistency.",
            "Switch reads to the replacement and retire versions that use the original object.",
            "Recheck dependency coverage after the rollback window before removing the original.",
        )
    if kind in {OperationKind.DROP_TABLE, OperationKind.DROP_COLUMN}:
        return (
            f"Keep {name} available while moving its readers and writers.",
            "If the data is still needed, add a replacement and validate the backfill.",
            "Retire affected versions and confirm coverage after the rollback window.",
            f"Remove {name} in its own migration once the transition is verified.",
        )
    shape_steps = (
        "Update affected versions to name their SELECT and INSERT columns explicitly.",
        "Verify old and new versions together before changing the table shape.",
    ) if shape_dependency else ()
    if kind == OperationKind.SET_NOT_NULL or (
        kind == OperationKind.ADD_COLUMN and operation.columns and not operation.columns[0].nullable
    ):
        return (
            "For a new column, start with a nullable definition.",
            "Update writers and backfill missing values in bounded batches.",
            "Validate that stored rows and deployed writers satisfy NOT NULL before enforcing it.",
        ) + shape_steps
    if shape_steps:
        return shape_steps
    if kind in {OperationKind.CREATE_INDEX, OperationKind.DROP_INDEX}:
        return ("Review query plans, locking and index dependencies before applying the change.",)
    if kind in {
        OperationKind.ADD_CONSTRAINT, OperationKind.DROP_CONSTRAINT, OperationKind.DROP_NOT_NULL,
    }:
        return ("Validate existing data and the assumptions made by deployed readers and writers.",)
    if operation.status == "unknown":
        return ("Inspect the source statement and verify its effects in a supported rehearsal.",)
    if operation.has_expression or any(column.has_default for column in operation.columns):
        return ("Verify the expression or default against fixture data and deployed writers.",)
    return ()
