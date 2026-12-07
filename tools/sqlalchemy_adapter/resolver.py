"""Resolve a conservative subset of PostgreSQL templates against a pinned snapshot."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import SqlglotError

MAX_TEMPLATE_CHARS = 16_384
MAX_DEPENDENCIES = 128
_FOLD_ASCII = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_RELATION_GAPS = {"view", "materialized_view", "foreign_table", "partitioned_table", "partition"}
_OPERATIONS = {
    exp.Select: "SELECT", exp.Insert: "INSERT", exp.Update: "UPDATE", exp.Delete: "DELETE",
}


@dataclass(frozen=True, order=True, slots=True)
class Dependency:
    schema: str
    table: str
    kind: str
    column: str = ""


@dataclass(frozen=True, slots=True)
class Resolution:
    operation: str | None = None
    dependencies: tuple[Dependency, ...] = ()
    gap: str | None = None


class _Gap(Exception):
    pass


class _QuietPostgres(Postgres):
    class Parser(Postgres.Parser):
        def _warn_unsupported(self) -> None:
            # SQLGlot's fallback warning includes the original statement.
            raise _Gap("unsupported_scope")


_POSTGRES = _QuietPostgres()


def _identifier(node: exp.Expr | None) -> str:
    if not isinstance(node, exp.Identifier):
        raise _Gap("unsupported_scope")
    return node.name if node.quoted else node.name.translate(_FOLD_ASCII)


@dataclass(frozen=True, slots=True)
class _Relation:
    schema: str
    name: str
    columns: tuple[str, ...]

    def reference(self, kind: str, column: str = "") -> Dependency:
        return Dependency(self.schema, self.name, kind, column)


class SnapshotResolver:
    """Use canonical names from a snapshot detail response, never names from values."""

    def __init__(self, snapshot: dict, *, search_path: Sequence[str] | None = None):
        self.snapshot_sha256 = snapshot["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", self.snapshot_sha256):
            raise ValueError("Expected a canonical snapshot SHA-256")
        manifest = snapshot["manifest"]
        if (manifest["manifest_version"], manifest["postgres_major"]) != (1, 16):
            raise ValueError("Expected a PostgreSQL 16 snapshot manifest")
        schemas = {schema["name"] for schema in manifest["schemas"]}
        self._path = tuple(search_path or ())
        if not set(self._path) <= schemas:
            raise ValueError("Search path must use exact schema names in the pinned snapshot")
        self._relations = {
            (schema["name"], table["name"]): _Relation(
                schema["name"], table["name"],
                tuple(c["name"] for c in sorted(table["columns"], key=lambda c: c["position"])),
            )
            for schema in manifest["schemas"]
            for table in schema["tables"]
        }
        self._unsupported = {
            (item["schema"], item["relation"])
            for item in manifest["unsupported_features"]
            if item["kind"] in _RELATION_GAPS
        }

    def _relation(self, table: exp.Expr, *, use_search_path: bool) -> tuple[str, _Relation]:
        if not isinstance(table, exp.Table) or table.args.get("catalog"):
            raise _Gap("unsupported_scope")
        name = _identifier(table.this)
        alias = table.args.get("alias")
        if alias and alias.args.get("columns"):
            raise _Gap("unsupported_scope")
        binding = _identifier(alias.this) if alias else name
        schema = table.args.get("db")
        path = (_identifier(schema),) if schema is not None else (
            self._path if use_search_path else ()
        )
        if not path:
            raise _Gap("unproven_search_path")
        for schema_name in path:
            key = (schema_name, name)
            if key in self._unsupported:
                raise _Gap("unsupported_relation")
            if key in self._relations:
                return binding, self._relations[key]
        raise _Gap("unknown_relation")

    def resolve(self, statement: str, *, use_search_path: bool = True) -> Resolution:
        if len(statement) > MAX_TEMPLATE_CHARS:
            return Resolution(gap="template_too_large")
        try:
            statements = [node for node in _POSTGRES.parse(statement) if node is not None]
            if len(statements) != 1:
                raise _Gap("unsupported_scope")
            root = statements[0]
            operation = _OPERATIONS.get(type(root))
            if operation is None or any(
                isinstance(node, (exp.Query, exp.CTE, exp.Anonymous))
                for node in root.walk() if node is not root
            ):
                raise _Gap("unsupported_scope")
            return Resolution(operation, self._collect(root, use_search_path=use_search_path))
        except (SqlglotError, RecursionError):
            # Parser details can contain SQL and must stay on the application side.
            return Resolution(gap="unparseable_template")
        except _Gap as gap:
            return Resolution(gap=gap.args[0])

    def _collect(self, root: exp.Expr, *, use_search_path: bool) -> tuple[Dependency, ...]:
        joins = root.args.get("joins") or ()
        if isinstance(root, exp.Select):
            source = root.args.get("from_")
            if not source:
                return ()
            tables = [source.this]
            for join in joins:
                if join.args.get("using") or join.args.get("method"):
                    raise _Gap("unsupported_scope")
                tables.append(join.this)
        else:
            if root.args.get("from_") or root.args.get("using") or root.args.get("conflict"):
                raise _Gap("unsupported_scope")
            target = root.this
            tables = [target.this if isinstance(target, exp.Schema) else target]

        bindings = dict(self._relation(table, use_search_path=use_search_path) for table in tables)
        if len(tables) != len(bindings) or len(list(root.find_all(exp.Table))) != len(tables):
            raise _Gap("unsupported_scope")
        relations = tuple(bindings.values())
        join_prefixes = {id(join): tuple(bindings)[:index + 2] for index, join in enumerate(joins)}
        dependencies = {relation.reference("relation") for relation in relations}
        if isinstance(root, exp.Insert):
            dependencies.update(_insert_dependencies(root, relations[0]))
        aliases = set()
        if isinstance(root, exp.Select):
            aliases = {
                _identifier(projection.args["alias"])
                for projection in root.expressions if isinstance(projection, exp.Alias)
            }

        for column in root.find_all(exp.Column):
            if column.args.get("catalog"):
                raise _Gap("unsupported_scope")
            join = column.find_ancestor(exp.Join)
            names = join_prefixes[id(join)] if join is not None else bindings
            qualifier = column.args.get("table")
            if qualifier is not None:
                binding = _identifier(qualifier)
                relation = bindings[binding] if binding in names else None
                schema = column.args.get("db")
                if relation is None or (
                    schema is not None and relation.schema != _identifier(schema)
                ):
                    raise _Gap("unknown_qualifier")
                candidates = (relation,)
            else:
                candidates = tuple(bindings[name] for name in names)
            if isinstance(column.this, exp.Star):
                dependencies.update(relation.reference("row_shape") for relation in candidates)
                continue
            name = _identifier(column.this)
            if (
                qualifier is None and name in aliases and isinstance(column.parent, exp.Ordered)
                and isinstance(column.parent.parent, exp.Order)
                and column.parent.parent.parent is root
            ):
                continue  # ORDER BY resolves a bare output alias before a column of the same name.
            matches = [relation for relation in candidates if name in relation.columns]
            if len(matches) != 1:
                raise _Gap("ambiguous_column" if matches else "unknown_column")
            dependencies.add(matches[0].reference("column", name))

        for star in root.find_all(exp.Star):
            if isinstance(star.parent, (exp.Select, exp.Returning)):
                dependencies.update(relation.reference("row_shape") for relation in relations)
            elif not isinstance(star.parent, (exp.Column, exp.Count)):
                raise _Gap("unsupported_scope")
        if len(dependencies) > MAX_DEPENDENCIES:
            raise _Gap("too_many_dependencies")
        return tuple(sorted(dependencies))


def _insert_dependencies(root: exp.Insert, relation: _Relation) -> set[Dependency]:
    values = root.expression
    if not isinstance(values, exp.Values):
        raise _Gap("unsupported_scope")
    target = root.this
    widths = {len(row.expressions) for row in values.expressions}
    if len(widths) != 1:
        raise _Gap("unsupported_scope")
    width = widths.pop()
    if isinstance(target, exp.Schema):
        columns = tuple(_identifier(column) for column in target.expressions)
        result = set()
    else:
        columns = relation.columns[:width]
        result = {relation.reference("positional_insert")}
    if len(columns) != width or not set(columns) <= set(relation.columns):
        raise _Gap("unknown_column")
    return result | {relation.reference("column", name) for name in columns}
