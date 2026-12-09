"""Create a bounded public description of an observed rehearsal schema diff."""

import re

from app.analysis.diff import RenameIntent, compare_manifests
from app.analysis.operations import MigrationProjection
from app.api.schemas.internal_runner import (
    MAX_REHEARSAL_CHANGES,
    RehearsalSchemaChange,
    RehearsalSchemaDiff,
)

_IDENTIFIER = re.compile(r"[a-z_][a-z_0-9]{0,62}")


def _safe_name(value: str | None) -> str | None:
    return value if value and _IDENTIFIER.fullmatch(value) else None


def rehearsal_diff(
    before: dict, after: dict, projection: MigrationProjection,
) -> RehearsalSchemaDiff:
    renames = (
        RenameIntent(table.schema, table.name, column.name, column.original.name)
        for table in projection.tables for column in table.columns
        if column.original is not None and column.original.name != column.name
    )
    observed = compare_manifests(before, after, renames=renames)
    return RehearsalSchemaDiff(
        total_changes=len(observed),
        changes=[
            RehearsalSchemaChange(
                schema_name=_safe_name(change.schema), table=_safe_name(change.table),
                name=_safe_name(change.name), object_type=change.object_type,
                operation=change.operation,
                new_name=(
                    _safe_name(change.after["name"]) if change.operation == "renamed" else None
                ),
            )
            for change in observed[:MAX_REHEARSAL_CHANGES]
        ],
    )
