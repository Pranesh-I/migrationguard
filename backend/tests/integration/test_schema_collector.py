import json
import os
import subprocess
import sys
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy.engine import make_url

from app.analysis.schema import canonicalize_manifest

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[3]
COLLECTOR = ROOT / "tools/collector/collect.py"
BASELINE = ROOT / "demo/shopsphere/baseline/010-schema-and-seed.sql"


@pytest.fixture(scope="module")
def target():
    admin = make_url(os.environ["TEST_DATABASE_ADMIN_URL"]).set(drivername="postgresql")
    suffix = uuid4().hex
    name, login = f"mg_target_{suffix}", f"mg_collector_{suffix}"
    db, role = sql.Identifier(name), sql.Identifier(login)
    password = token_hex(24)
    with psycopg.connect(admin.render_as_string(hide_password=False), autocommit=True) as server:
        try:
            server.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                role, sql.Literal(password),
            ))
            server.execute(sql.SQL("CREATE DATABASE {}").format(db))
            server.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {} FROM PUBLIC").format(db))
            server.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db, role))
            owner = admin.set(database=name).render_as_string(hide_password=False)
            with psycopg.connect(owner, autocommit=True) as connection:
                connection.execute(BASELINE.read_text(encoding="utf-8"))
                connection.execute('CREATE SCHEMA "EmptySchema"')
                connection.execute('CREATE SCHEMA "CaseSensitive"')
                connection.execute('CREATE TABLE "CaseSensitive"."MixedCase" ("QuotedID" int)')
                connection.execute("CREATE VIEW public.directory AS SELECT id FROM public.users")
            yield admin.set(database=name, username=login, password=password).render_as_string(
                hide_password=False,
            ), owner
        finally:
            server.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(db))
            server.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(role))


def run_collector(dsn, *schemas, timeout="5000"):
    args = [arg for schema in schemas for arg in ("--schema", schema)]
    return subprocess.run(
        [sys.executable, str(COLLECTOR), *args, "--timeout-ms", timeout],
        env=os.environ | {"COLLECTOR_DATABASE_URL": dsn}, check=False,
        capture_output=True, text=True, encoding="utf-8", timeout=25,
    )


def test_cli_exports_exact_catalog_metadata_and_only_allowlisted_schemas(target):
    dsn, _ = target
    result = run_collector(dsn, "public", "EmptySchema")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert run_collector(dsn, "EmptySchema", "public").stdout == result.stdout
    normalized = canonicalize_manifest(result.stdout.encode("utf-8"))
    assert canonicalize_manifest(normalized.canonical_bytes) == normalized
    manifest = json.loads(result.stdout)
    assert manifest["manifest_version"] == 1
    assert manifest["postgres_major"] == 16
    empty, shop = manifest["schemas"]
    assert empty == {"name": "EmptySchema", "tables": []}
    assert shop["name"] == "public"
    orders, payments, users = shop["tables"]
    assert [table["name"] for table in shop["tables"]] == ["orders", "payments", "users"]
    assert [column["name"] for column in users["columns"]] == [
        "id", "email", "display_name", "created_at",
    ]
    assert [column["position"] for column in users["columns"]] == [1, 2, 3, 4]
    assert users["columns"][0]["identity"] == "d"
    assert users["columns"][1]["type"] == "text"
    assert users["columns"][1]["nullable"] is False
    assert users["columns"][3]["default"] == "CURRENT_TIMESTAMP"
    assert any(c["name"] == "users_email_key" and c["kind"] == "u" for c in users["constraints"])
    assert any(c["definition"] == "FOREIGN KEY (user_id) REFERENCES public.users(id)"
               for c in orders["constraints"])
    assert any(i["name"] == "payments_order_id_idx" and not i["unique"]
               for i in payments["indexes"])
    assert manifest["unsupported_features"] == [{
        "schema": "public", "relation": "directory", "name": "directory", "kind": "view",
    }]
    assert "avery@example.test" not in result.stdout
    quoted = run_collector(dsn, "CaseSensitive")
    assert quoted.returncode == 0, quoted.stderr
    assert json.loads(quoted.stdout)["schemas"][0]["tables"][0]["columns"][0]["name"] == "QuotedID"


def test_target_grants_deny_row_reads_and_mutations_and_cli_rejects_privileged_login(target):
    dsn, owner = target
    with psycopg.connect(dsn, autocommit=True) as conn:
        for statement in (
            "SELECT * FROM public.users",
            "UPDATE public.users SET display_name = 'changed'",
            "CREATE TABLE public.forbidden (id bigint)",
            "CREATE TEMP TABLE forbidden (id bigint)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
    result = run_collector(owner, "public")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "metadata-only login" in result.stderr
    assert owner not in result.stderr


@pytest.mark.parametrize(("schema", "timeout", "message"), [
    ("pg_catalog", "5000", "non-system schema"),
    ("missing_schema", "5000", "do not exist"),
    ("public", "0", "timeout must be between"),
])
def test_cli_rejects_invalid_scope_without_emitting_json(target, schema, timeout, message):
    dsn, _ = target
    result = run_collector(dsn, schema, timeout=timeout)
    assert result.returncode == 1
    assert result.stdout == ""
    assert message in result.stderr
    assert dsn not in result.stderr
