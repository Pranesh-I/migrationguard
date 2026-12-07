"""Extract ordered PostgreSQL migration intent without executing SQL."""

from collections.abc import Iterator, Sequence
from dataclasses import replace
from hashlib import sha256
from typing import Protocol

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType

from app.analysis.operations import (
    Catalog,
    ColumnShape,
    MigrationProjection,
    ObjectKey,
    Operation,
    StatementLocation,
)
from app.analysis.operations import (
    OperationKind as Kind,
)


class MigrationSource(Protocol):
    sequence: int
    path: str
    sql_text: str
    sha256: str


class _MigrationPostgres(Postgres):
    class Parser(Postgres.Parser):
        def _warn_unsupported(self) -> None:
            # The default warning includes submitted SQL. A Command node is enough for review.
            pass


_POSTGRES = _MigrationPostgres()
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_TYPES = {
    "TEXT", "VARCHAR", "CHAR", "INT", "BIGINT", "SMALLINT", "DECIMAL", "FLOAT", "DOUBLE",
    "BOOLEAN", "DATE", "TIME", "TIMESTAMP", "TIMESTAMPTZ", "UUID", "VARBINARY", "JSON", "JSONB",
}


class _Unsupported(ValueError):
    pass


def _name(node: exp.Expr | None) -> str:
    if isinstance(node, (exp.Column, exp.Table)):
        if any(node.args.get(part) for part in ("catalog", "db", "table", "alias")):
            raise _Unsupported("unsupported_identifier")
        node = node.this
    if not isinstance(node, exp.Identifier):
        raise _Unsupported("unsupported_identifier")
    name = node.name if node.quoted else node.name.translate(_ASCII_LOWER)
    if not name or len(name.encode("utf-8")) > 63:
        raise _Unsupported("unsupported_identifier")
    return name


def _table(node: exp.Expr | None) -> ObjectKey:
    if not isinstance(node, exp.Table) or node.args.get("catalog") or node.args.get("alias"):
        raise _Unsupported("unsupported_identifier")
    name = _name(node.this)
    schema = _name(node.args["db"]) if node.args.get("db") is not None else None
    return ObjectKey(schema, name, "table", name)


def _data_type(node: exp.Expr | None) -> str:
    if (
        not isinstance(node, exp.DataType) or not isinstance(node.this, exp.DType)
        or node.this.value not in _TYPES
    ):
        raise _Unsupported("unsupported_data_type")
    if any(
        not isinstance(param, exp.DataTypeParam)
        or not isinstance(param.this, exp.Literal) or not param.this.is_int
        for param in node.expressions
    ):
        raise _Unsupported("unsupported_data_type")
    return node.sql(dialect="postgres").lower()


def _column(node: exp.ColumnDef) -> tuple[ColumnShape, bool, str | None]:
    name, dtype = _name(node.this), _data_type(node.args.get("kind"))
    nullable, default, expression = True, False, False
    reason = None
    for constraint in node.args.get("constraints") or ():
        definition = constraint.kind
        if isinstance(definition, exp.NotNullColumnConstraint):
            nullable = bool(definition.args.get("allow_null"))
        elif isinstance(definition, exp.DefaultColumnConstraint):
            default = True
            expression = not isinstance(definition.this, (exp.Boolean, exp.Literal, exp.Null))
        else:
            reason = "column_constraint_unmodeled"
    return ColumnShape(name, dtype, nullable, default), expression, reason


def _alter_action(
    scope: ObjectKey, source: StatementLocation, action: exp.Expr, *, table_guarded: bool,
) -> Operation:
    options = {"table_guarded": table_guarded, "guarded": bool(action.args.get("exists"))}
    if isinstance(action, exp.AlterRename):
        return Operation(Kind.RENAME_TABLE, source, scope, new_name=_name(action.this), **options)
    if isinstance(action, exp.RenameColumn):
        key = replace(scope, kind="column", name=_name(action.this))
        return Operation(
            Kind.RENAME_COLUMN, source, key, new_name=_name(action.args.get("to")), **options,
        )
    if isinstance(action, exp.ColumnDef):
        key = replace(scope, kind="column", name=_name(action.this))
        try:
            column, expression, reason = _column(action)
        except _Unsupported as error:
            return Operation(Kind.ADD_COLUMN, source, key, reason=str(error), **options)
        return Operation(
            Kind.ADD_COLUMN, source, key, columns=(column,), has_expression=expression,
            reason=reason, **options,
        )
    if isinstance(action, exp.AlterColumn):
        key = replace(scope, kind="column", name=_name(action.this))
        if action.args.get("dtype") is not None:
            try:
                dtype = _data_type(action.args["dtype"])
            except _Unsupported as error:
                return Operation(Kind.ALTER_COLUMN_TYPE, source, key, reason=str(error), **options)
            return Operation(
                Kind.ALTER_COLUMN_TYPE, source, key, data_type=dtype,
                has_expression=bool(action.args.get("using")),
                reason="unsupported_collation" if action.args.get("collate") else None, **options,
            )
        allow_null = action.args.get("allow_null")
        if isinstance(allow_null, bool):
            return Operation(
                Kind.DROP_NOT_NULL if allow_null else Kind.SET_NOT_NULL, source, key, **options,
            )
    if isinstance(action, exp.Drop) and len(action.args.get("tables") or ()) == 1:
        name = _name(action.args["tables"][0])
        reason = "cascade" if action.args.get("cascade") else None
        if action.kind == "COLUMN":
            return Operation(
                Kind.DROP_COLUMN, source, replace(scope, kind="column", name=name),
                reason=reason, **options,
            )
        if action.kind == "CONSTRAINT":
            return Operation(
                Kind.DROP_CONSTRAINT, source, replace(scope, kind="constraint", name=name),
                reason=reason or "constraint_unmodeled", **options,
            )
    if isinstance(action, exp.AddConstraint):
        constraint = action.expressions[0] if len(action.expressions) == 1 else None
        target = (
            replace(scope, kind="constraint", name=_name(constraint.this))
            if isinstance(constraint, exp.Constraint) else scope
        )
        return Operation(Kind.ADD_CONSTRAINT, source, target, reason="constraint_unmodeled")
    return Operation(Kind.UNSUPPORTED, source, scope, reason="unsupported_alter_action")


def _create(node: exp.Create, source: StatementLocation) -> Operation:
    if node.kind == "INDEX" and isinstance(node.this, exp.Index):
        table = _table(node.this.args.get("table"))
        target = replace(table, kind="index", name=_name(node.this.this))
        return Operation(Kind.CREATE_INDEX, source, target, reason="index_unmodeled")
    if node.kind == "VIEW" and isinstance(node.this, exp.Table):
        return Operation(
            Kind.UNSUPPORTED, source, replace(_table(node.this), kind="view"),
            reason="unsupported_view",
        )
    if node.kind != "TABLE":
        return Operation(Kind.UNSUPPORTED, source, reason="unsupported_create")
    definition = node.this
    target = _table(definition.this if isinstance(definition, exp.Schema) else definition)
    options = {"guarded": bool(node.args.get("exists"))}
    if not isinstance(definition, exp.Schema) or any(
        node.args.get(flag) for flag in ("expression", "properties", "replace", "clone", "indexes")
    ) or any(not isinstance(item, exp.ColumnDef) for item in definition.expressions):
        return Operation(
            Kind.CREATE_TABLE, source, target, reason="unsupported_create_table", **options,
        )
    try:
        columns = [_column(item) for item in definition.expressions]
    except _Unsupported as error:
        return Operation(Kind.CREATE_TABLE, source, target, reason=str(error), **options)
    names = [column.name for column, _, _ in columns]
    reason = "duplicate_column" if len(set(names)) != len(names) else next(
        (problem for _, _, problem in columns if problem is not None), None,
    )
    return Operation(
        Kind.CREATE_TABLE, source, target, columns=tuple(column for column, _, _ in columns),
        has_expression=any(expression for _, expression, _ in columns), reason=reason, **options,
    )


def _operations(node: exp.Expr, source: StatementLocation) -> list[Operation]:
    if isinstance(node, exp.Command):
        return [Operation(Kind.UNSUPPORTED, source, reason="parser_fallback")]
    if isinstance(node, exp.Transaction) and not any(node.args.values()):
        return [Operation(Kind.BEGIN_TRANSACTION, source, status="noop")]
    if isinstance(node, exp.Commit) and node.args.get("chain") is None:
        return [Operation(Kind.COMMIT_TRANSACTION, source, status="noop")]
    if isinstance(node, exp.Alter) and node.kind == "TABLE":
        table = _table(node.this)
        actions = node.args.get("actions") or ()
        if not actions:
            return [Operation(Kind.UNSUPPORTED, source, table, reason="unsupported_alter_action")]
        operations = [
            _alter_action(table, source, action, table_guarded=bool(node.args.get("exists")))
            for action in actions
        ]
        if len(operations) > 1 or any(
            node.args.get(flag) for flag in ("only", "options", "cascade", "not_valid")
        ):
            # PostgreSQL schedules compound ALTER work internally, so preserve intent for review.
            reason = "multi_action_alter" if len(operations) > 1 else "unsupported_alter_options"
            return [replace(item, reason=item.reason or reason) for item in operations]
        return operations
    if isinstance(node, exp.Create):
        return [_create(node, source)]
    if isinstance(node, exp.Drop) and node.kind in {"TABLE", "INDEX"}:
        kind = Kind.DROP_TABLE if node.kind == "TABLE" else Kind.DROP_INDEX
        tables = node.args.get("tables") or ()
        suffix = "cascade" if node.args.get("cascade") else None
        if len(tables) != 1:
            suffix = suffix or "multi_object_drop"
        if kind == Kind.DROP_INDEX:
            suffix = suffix or "index_unmodeled"
        if any(node.args.get(flag) for flag in ("concurrently", "force", "temporary", "purge")):
            suffix = suffix or "unsupported_drop_options"
        return [
            Operation(
                kind, source, replace(_table(table), table=None, kind="index")
                if kind == Kind.DROP_INDEX else _table(table),
                guarded=bool(node.args.get("exists")), reason=suffix,
            ) for table in tables
        ]
    return [Operation(Kind.UNSUPPORTED, source, reason="unsupported_statement")]


def _statement_spans(sql: str) -> Iterator[tuple[int, int, str | None]]:
    try:
        tokens = _POSTGRES.tokenize(sql)
    except (SqlglotError, RecursionError):
        yield 0, len(sql), "tokenization_error"
        return
    start = None
    depth = 0
    for index, token in enumerate(tokens):
        if token.token_type == TokenType.SEMICOLON and depth == 0:
            if start is not None:
                yield start, token.end + 1, None
                start = None
            continue
        if start is None:
            start = token.start
            if token.text.upper() == "COPY":
                yield start, len(sql), "unsupported_copy"
                return
        if token.token_type == TokenType.L_PAREN:
            depth += 1
        elif token.token_type == TokenType.R_PAREN:
            depth = max(0, depth - 1)
        if token.token_type == TokenType.BEGIN and index + 1 < len(tokens):
            following = tokens[index + 1]
            if following.text.upper() == "ATOMIC" and following.token_type != TokenType.IDENTIFIER:
                yield start, len(sql), "unsupported_atomic_body"
                return
    if start is not None:
        yield start, tokens[-1].end + 1, None


def _extract(sql: str, source: StatementLocation) -> list[Operation]:
    try:
        nodes = [node for node in _POSTGRES.parse(sql) if node is not None]
        if len(nodes) == 1:
            operations = _operations(nodes[0], source)
            if operations:
                return operations
        reason = "unsupported_statement"
    except (SqlglotError, RecursionError):
        reason = "parse_error"
    except _Unsupported as error:
        reason = str(error)
    return [Operation(Kind.UNSUPPORTED, source, reason=reason)]


def project_migration(
    files: Sequence[MigrationSource], baseline: dict, *, search_path: Sequence[str] | None = None,
) -> MigrationProjection:
    """Project immutable uploaded files on a validated snapshot, using its proven search path."""
    ordered = sorted(files, key=lambda source: source.sequence)
    if not ordered or [file.sequence for file in ordered] != list(range(1, len(ordered) + 1)):
        raise ValueError("Migration files must have contiguous sequence numbers starting at one")
    for file in ordered:
        try:
            digest = sha256(file.sql_text.encode("utf-8")).hexdigest()
        except UnicodeError:
            raise ValueError("Migration file must be valid UTF-8") from None
        if digest != file.sha256:
            raise ValueError("Migration file hash does not match its stored bytes")

    catalog = Catalog(baseline, search_path)
    complete = True
    operations = []
    for file in ordered:
        for ordinal, (start, end, problem) in enumerate(_statement_spans(file.sql_text), 1):
            source = StatementLocation(file.path, file.sequence, ordinal, start, end)
            if problem is not None:
                current = [Operation(Kind.UNSUPPORTED, source, reason=problem)]
            else:
                current = _extract(file.sql_text[start:end], source)
            if complete:
                current = [catalog.apply(operation) for operation in current]
                complete = all(item.status != "unknown" for item in current)
            else:
                current = [
                    replace(item, reason=item.reason or "prior_state_unknown")
                    if item.status == "unknown" else item for item in current
                ]
            operations.extend(current)
    return MigrationProjection(
        tuple(operations), tuple(catalog.tables[key] for key in sorted(catalog.tables)), complete,
    )
