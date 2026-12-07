import json
import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, text

from tools.sqlalchemy_adapter import SnapshotResolver, TelemetryAdapter


def snapshot(*schemas):
    return {
        "sha256": "a" * 64,
        "manifest": {
            "manifest_version": 1,
            "postgres_major": 16,
            "schemas": [
                {"name": schema, "tables": [
                    {"name": table, "columns": [
                        {"name": col, "position": position}
                        for position, col in reversed(list(enumerate(columns, 1)))
                    ]}
                    for table, columns in tables.items()
                ]}
                for schema, tables in schemas
            ],
            "unsupported_features": [
                {"schema": "public", "kind": "view", "relation": "user_view", "name": "user_view"},
            ],
        },
    }


@pytest.fixture
def resolver():
    return SnapshotResolver(snapshot(
        ("public", {
            "users": ("id", "email", "display_name"), "orders": ("id", "user_id", "total"),
        }),
        ("Archive", {"users": ("id", "old_email"), "Users": ("ID", "Email")}),
    ), search_path=("public", "Archive"))


@pytest.mark.parametrize(("statement", "operation", "expected"), [
    (
        "SELECT u.email FROM users u JOIN orders o ON o.user_id=u.id "
        "WHERE o.total > %(threshold)s ORDER BY u.display_name",
        "SELECT",
        {("users", "email"), ("users", "id"), ("users", "display_name"),
         ("orders", "user_id"), ("orders", "total")},
    ),
    ("SELECT u.email AS label FROM users u ORDER BY label", "SELECT", {("users", "email")}),
    ("SELECT email FROM USERS WHERE id = $1", "SELECT", {("users", "email"), ("users", "id")}),
    ("UPDATE users SET email = %s WHERE id = :id", "UPDATE", {("users", "email"), ("users", "id")}),
    ("DELETE FROM users AS u WHERE u.id = %s RETURNING email", "DELETE",
     {("users", "email"), ("users", "id")}),
    ("INSERT INTO users (email) VALUES (%s) RETURNING id", "INSERT",
     {("users", "email"), ("users", "id")}),
    ("INSERT INTO users VALUES (%s, %s), (%s, %s)", "INSERT",
     {("users", "id"), ("users", "email")}),
])
def test_resolves_known_query_patterns(resolver, statement, operation, expected):
    result = resolver.resolve(statement)
    assert result.gap is None
    assert result.operation == operation
    columns = {(dep.table, dep.column) for dep in result.dependencies if dep.kind == "column"}
    assert columns == expected
    if "INSERT INTO users VALUES" in statement:
        assert any(dep.kind == "positional_insert" for dep in result.dependencies)


def test_shape_and_case_are_preserved(resolver):
    result = resolver.resolve(
        'SELECT a.*, COUNT(*) FROM "Archive"."Users" a JOIN public.users u ON a."ID" = u.id '
        "WHERE u.email <> 'literal %s'"
    )
    assert result.gap is None
    assert {(dep.schema, dep.table, dep.kind, dep.column) for dep in result.dependencies} == {
        ("Archive", "Users", "relation", ""), ("Archive", "Users", "row_shape", ""),
        ("Archive", "Users", "column", "ID"), ("public", "users", "relation", ""),
        ("public", "users", "column", "id"), ("public", "users", "column", "email"),
    }
    assert resolver.resolve("SELECT COUNT(*) FROM users").dependencies[0].kind == "relation"
    unqualified = resolver.resolve("SELECT email FROM users")
    assert {dep.schema for dep in unqualified.dependencies} == {"public"}


def test_join_conditions_use_only_visible_relations(resolver):
    result = resolver.resolve(
        'SELECT o.total FROM users u JOIN orders o ON email IS NOT NULL '
        'JOIN "Archive"."Users" a ON a."ID"=u.id'
    )
    assert result.gap is None
    assert resolver.resolve(
        'SELECT o.total FROM users u JOIN orders o ON a."ID"=u.id '
        'JOIN "Archive"."Users" a ON a."ID"=u.id'
    ).gap == "unknown_qualifier"


@pytest.mark.parametrize(("statement", "reason"), [
    ("SELECT id FROM users u JOIN orders o ON u.id=o.user_id", "ambiguous_column"),
    ("SELECT x.email FROM users u", "unknown_qualifier"),
    ("SELECT contact FROM users", "unknown_column"),
    ("SELECT id FROM user_view", "unsupported_relation"),
    ("SELECT * FROM missing", "unknown_relation"),
    ("WITH x AS (SELECT id FROM users) SELECT id FROM x", "unsupported_scope"),
    ("SELECT * FROM users NATURAL JOIN orders", "unsupported_scope"),
    ("SELECT * FROM users JOIN orders USING (id)", "unsupported_scope"),
    ("INSERT INTO users SELECT * FROM users", "unsupported_scope"),
    ("SELECT email FROM users; SELECT id FROM users", "unsupported_scope"),
    ("SELECT FROM )", "unparseable_template"),
])
def test_unresolved_queries_produce_only_gap_codes(resolver, statement, reason):
    result = resolver.resolve(statement)
    assert result.gap == reason
    assert result.dependencies == ()


def test_unqualified_resolution_requires_proven_path(resolver):
    result = resolver.resolve("SELECT email FROM users", use_search_path=False)
    assert result.gap == "unproven_search_path"
    assert resolver.resolve("SELECT email FROM public.users", use_search_path=False).gap is None
    unconfigured = SnapshotResolver(snapshot(("public", {"users": ("id",)})))
    assert unconfigured.resolve("SELECT id FROM users").gap == "unproven_search_path"


def test_parser_fallback_does_not_log_query_text(resolver, caplog):
    assert resolver.resolve("VACUUM synthetic_private_relation").gap == "unsupported_scope"
    assert "synthetic_private_relation" not in caplog.text


def test_real_postgres_capture_and_retry(caplog):
    url = os.getenv("TEST_DATABASE_ADMIN_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_ADMIN_URL for the PostgreSQL adapter test")
    target = create_engine(url)
    other = create_engine(url)
    schema = "adapter_" + uuid4().hex
    resolver = SnapshotResolver(snapshot((schema, {"users": ("id", "email")})))
    try:
        with target.connect() as connection:
            connection.exec_driver_sql(f"CREATE SCHEMA {schema}")
            connection.exec_driver_sql(f"CREATE TABLE {schema}.users (id int, email text)")
            adapter = TelemetryAdapter(target, resolver, "order-v1", capacity=2)
            try:
                connection.execute(
                    text(f"INSERT INTO {schema}.users VALUES (:id, :email)"),
                    {"id": 1, "email": "synthetic_private_bind@example.test"},
                )
                connection.exec_driver_sql(
                    f"SELECT email FROM {schema}.users WHERE email <> 'synthetic-private-literal'"
                )
                connection.exec_driver_sql("SELECT 1")  # Queue full.
                with other.connect() as unrelated:
                    unrelated.exec_driver_sql("SELECT 2")

                attempts = []

                def fail(body):
                    attempts.append(body)
                    raise OSError("temporary transport failure")

                with pytest.raises(OSError, match="temporary transport failure"):
                    adapter.flush(fail)
                assert not adapter.flush(lambda body: attempts.append(body) or False)
                assert adapter.flush(lambda body: attempts.append(body) or True)
                assert attempts[0] == attempts[1] == attempts[2]
                payload = json.loads(attempts[0])
                assert UUID(payload["batch_id"]).version == 4
                sent_at = datetime.fromisoformat(payload["sent_at"])
                assert sent_at.tzinfo is UTC
                assert all(
                    datetime.fromisoformat(item["observed_at"]) <= sent_at
                    for item in payload["observations"]
                )
                assert payload["snapshot_sha256"] == "a" * 64
                assert payload["coverage"] == {"seen": 2, "unresolved": 0, "dropped": 1, "gaps": {}}
                assert {o["column"] for o in payload["observations"]} == {"", "id", "email"}
                for private in (b"synthetic", b"WHERE", b"INSERT INTO", b"%(", b"postgresql://"):
                    assert private not in attempts[0]
                assert "synthetic-private-literal" not in caplog.text

                connection.exec_driver_sql(
                    f"SELECT email FROM (SELECT email FROM {schema}.users) AS derived"
                )
                assert adapter.flush(lambda body: attempts.append(body) or True)
                unresolved = json.loads(attempts[-1])
                assert unresolved["observations"] == []
                assert unresolved["coverage"] == {
                    "seen": 1, "unresolved": 1, "dropped": 0, "gaps": {"unsupported_scope": 1},
                }

                connection.exec_driver_sql(
                    f"SELECT 3 FROM {schema}.users",
                    execution_options={"migrationguard_telemetry_skip": True},
                )
                assert not adapter.flush(lambda _: True)
                assert adapter.flush(lambda body: attempts.append(body) or True, heartbeat=True)
                assert json.loads(attempts[-1])["observations"] == []
                assert json.loads(attempts[-1])["batch_id"] != payload["batch_id"]
            finally:
                adapter.close()
            assert not event.contains(target, "after_cursor_execute", adapter._capture)
            connection.rollback()
    finally:
        target.dispose()
        other.dispose()
