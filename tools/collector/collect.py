"""Export a PostgreSQL 16 schema manifest using a metadata-only login."""

import argparse
import json
import os
import sys

import psycopg
from psycopg.rows import dict_row

SCOPED = """
    WITH scoped AS (
        SELECT c.oid, n.nspname::text AS schema, c.relname::text AS relation,
               c.relkind, c.relispartition, c.relrowsecurity
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname::text = ANY(%s)
    ), tables AS (
        SELECT * FROM scoped WHERE relkind = 'r' AND NOT relispartition
    )
"""

QUERIES = {
    "tables": "SELECT schema, relation FROM tables ORDER BY schema, relation",
    "columns": """
        SELECT t.schema, t.relation, a.attname::text AS name, a.attnum AS position,
               format_type(a.atttypid, a.atttypmod) AS type, NOT a.attnotnull AS nullable,
               CASE WHEN a.attgenerated = '' THEN pg_get_expr(d.adbin, d.adrelid) END AS "default",
               NULLIF(a.attidentity, '') AS identity,
               CASE WHEN a.attgenerated <> '' THEN pg_get_expr(d.adbin, d.adrelid) END AS generated
        FROM tables t JOIN pg_attribute a ON a.attrelid = t.oid
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attnum > 0 AND NOT a.attisdropped
        ORDER BY t.schema, t.relation, a.attnum
    """,
    "constraints": """
        SELECT t.schema, t.relation, c.conname::text AS name, c.contype::text AS kind,
               pg_get_constraintdef(c.oid) AS definition, c.convalidated AS validated
        FROM tables t JOIN pg_constraint c ON c.conrelid = t.oid
        ORDER BY t.schema, t.relation, c.conname
    """,
    "indexes": """
        SELECT t.schema, t.relation, c.relname::text AS name,
               pg_get_indexdef(i.indexrelid) AS definition,
               i.indisunique AS "unique", i.indisprimary AS "primary", i.indisvalid AS valid
        FROM tables t JOIN pg_index i ON i.indrelid = t.oid
        JOIN pg_class c ON c.oid = i.indexrelid
        ORDER BY t.schema, t.relation, c.relname
    """,
}

FEATURES = """
    SELECT schema, relation, relation AS name,
           CASE WHEN relispartition THEN 'partition'
                WHEN relkind = 'p' THEN 'partitioned_table'
                WHEN relkind = 'v' THEN 'view'
                WHEN relkind = 'm' THEN 'materialized_view'
                ELSE 'foreign_table' END AS kind
    FROM scoped WHERE relispartition OR relkind IN ('p', 'v', 'm', 'f')
    UNION ALL
    SELECT s.schema, s.relation, g.tgname::text, 'trigger'
    FROM scoped s JOIN pg_trigger g ON g.tgrelid = s.oid WHERE NOT g.tgisinternal
    UNION ALL
    SELECT schema, relation, relation, 'row_level_security'
    FROM scoped WHERE relrowsecurity
    UNION ALL
    SELECT s.schema, s.relation, s.relation, 'inheritance'
    FROM tables s WHERE EXISTS (
        SELECT 1 FROM pg_inherits i WHERE s.oid IN (i.inhrelid, i.inhparent)
    )
    UNION ALL
    SELECT t.schema, t.relation, a.attname::text, 'generated_column'
    FROM tables t JOIN pg_attribute a ON a.attrelid = t.oid WHERE a.attgenerated <> ''
    UNION ALL
    SELECT n.nspname::text, NULL, e.extname::text, 'extension'
    FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
    WHERE n.nspname::text = ANY(%s)
    ORDER BY schema, relation, kind, name
"""

PRIVILEGED = """
    SELECT current_setting('is_superuser') = 'on'
       OR has_database_privilege(current_database(), 'CREATE,TEMPORARY')
       OR EXISTS (
           SELECT 1 FROM pg_namespace n
           WHERE n.nspname::text = ANY(%s) AND has_schema_privilege(n.oid, 'CREATE')
       )
       OR EXISTS (
           SELECT 1 FROM scoped s WHERE s.relkind IN ('r', 'p', 'v', 'm', 'f') AND (
               has_table_privilege(s.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
               OR has_any_column_privilege(s.oid, 'SELECT,INSERT,UPDATE')
           )
       ) AS privileged
"""


class CollectionError(Exception):
    """A message safe to report without printing connection details or SQL."""


def _schemas(values: list[str]) -> list[str]:
    if not 1 <= len(values) <= 32 or any(
        not value or len(value.encode()) > 63 or "\0" in value
        or value.startswith("pg_") or value == "information_schema" for value in values
    ):
        raise CollectionError("Provide 1 to 32 valid non-system schema names")
    return sorted(set(values))


def collect(dsn: str, schemas: list[str], timeout_ms: int) -> dict:
    names = _schemas(schemas)
    if not 1 <= timeout_ms <= 30000:
        raise CollectionError("Catalog timeout must be between 1 and 30000 milliseconds")
    with psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute("SELECT set_config('statement_timeout', %s, true)", (str(timeout_ms),))
            conn.execute("SET LOCAL search_path = pg_catalog")
            major = conn.info.server_version // 10000
            if major != 16:
                raise CollectionError("The schema collector requires PostgreSQL 16")
            exists = conn.execute(
                "SELECT nspname FROM pg_namespace WHERE nspname::text = ANY(%s)", (names,),
            )
            if {row["nspname"] for row in exists} != set(names):
                raise CollectionError("One or more allowlisted schemas do not exist")
            if conn.execute(SCOPED + PRIVILEGED, (names, names)).fetchone()["privileged"]:
                raise CollectionError("Use a metadata-only login without row or write privileges")

            rows = {
                category: conn.execute(SCOPED + query, (names,)).fetchall()
                for category, query in QUERIES.items()
            }
            features = conn.execute(SCOPED + FEATURES, (names, names)).fetchall()
    return manifest_from_catalog(names, major, rows, features)


def manifest_from_catalog(names: list[str], major: int, rows: dict, features: list) -> dict:
    by_schema: dict[str, list] = {name: [] for name in names}
    tables = {}
    for row in rows["tables"]:
        table = {"name": row["relation"], "columns": [], "constraints": [], "indexes": []}
        tables[row["schema"], row["relation"]] = table
        by_schema[row["schema"]].append(table)
    for category in ("columns", "constraints", "indexes"):
        for row in rows[category]:
            fields = row.copy()
            tables[fields.pop("schema"), fields.pop("relation")][category].append(fields)
    return {
        "manifest_version": 1, "postgres_major": major,
        "schemas": [{"name": name, "tables": by_schema[name]} for name in names],
        "unsupported_features": features,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", action="append", required=True, help="Exact schema name")
    parser.add_argument("--timeout-ms", type=int, default=5000, help="Catalog statement timeout")
    args = parser.parse_args()
    dsn = os.environ.get("COLLECTOR_DATABASE_URL")
    if not dsn:
        parser.exit(1, "COLLECTOR_DATABASE_URL is required\n")
    try:
        result = collect(dsn, args.schema, args.timeout_ms)
    except CollectionError as error:
        parser.exit(1, f"{error}\n")
    except (psycopg.Error, OSError, UnicodeError):
        parser.exit(1, "The schema collector could not read the target catalog\n")
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
