import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.analysis.operations import ObjectKey
from app.analysis.parser import project_migration
from app.analysis.rules import Severity, evaluate_rules
from app.analysis.schema import canonicalize_manifest
from app.api.schemas.dependencies import DependencyExplorer
from app.db.models import MigrationFile
from tests.integration.browser import browser_headers, register
from tests.integration.tenants import API

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[3]
COLLECTOR = ROOT / "tools/collector/collect.py"
BASELINE = ROOT / "demo/shopsphere/baseline/010-schema-and-seed.sql"
SHOPSPHERE_MIGRATIONS = BASELINE.parent.parent / "migrations"


@contextmanager
def isolated_target():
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
                connection.execute('''
                    CREATE TABLE "CaseSensitive"."MixedCase" (
                        "QuotedID" int, "TenantID" int,
                        CONSTRAINT "MixedPK" PRIMARY KEY ("TenantID", "QuotedID")
                    );
                    CREATE SCHEMA "OtherCase";
                    CREATE TABLE "OtherCase"."MixedCase" (
                        "Region" text, "ExternalID" int,
                        CONSTRAINT "MixedUnique" UNIQUE ("Region", "ExternalID")
                    );
                ''')
                connection.execute("CREATE VIEW public.directory AS SELECT id FROM public.users")
            yield admin.set(database=name, username=login, password=password).render_as_string(
                hide_password=False,
            ), owner
        finally:
            server.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(db))
            server.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(role))


@pytest.fixture(scope="module")
def target():
    with isolated_target() as database:
        yield database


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


def test_collector_keeps_composite_keys_and_same_named_tables_in_their_schemas(target):
    dsn, _ = target
    result = run_collector(dsn, "OtherCase", "EmptySchema", "CaseSensitive")
    assert result.returncode == 0, result.stderr
    normalized = canonicalize_manifest(result.stdout.encode("utf-8"))
    manifest = json.loads(normalized.canonical_bytes)
    case, empty, other = manifest["schemas"]
    assert empty == {"name": "EmptySchema", "tables": []}
    assert (case["name"], other["name"]) == ("CaseSensitive", "OtherCase")
    left, = case["tables"]
    right, = other["tables"]
    assert left["name"] == right["name"] == "MixedCase"
    assert [column["name"] for column in left["columns"]] == ["QuotedID", "TenantID"]
    assert [column["name"] for column in right["columns"]] == ["Region", "ExternalID"]
    assert left["constraints"][0]["definition"] == 'PRIMARY KEY ("TenantID", "QuotedID")'
    assert right["constraints"][0]["definition"] == 'UNIQUE ("Region", "ExternalID")'


def test_shopsphere_workflow_keeps_exact_original_inputs_after_baseline_changes(
    client, seed_inventory, engine,
):
    admin = register(client, "baseline-workflow")
    inventory = seed_inventory(admin)
    scope = f"{API}/environments/{inventory.environment_id}"
    headers = browser_headers(client)

    def post(path, body):
        response = client.post(scope + path, json=body, headers=headers)
        assert response.status_code == (200 if path == "/baseline" else 201), response.text
        return response.json()

    def capture(dsn):
        result = run_collector(dsn, "public")
        assert result.returncode == 0, result.stderr
        manifest = canonicalize_manifest(result.stdout.encode("utf-8"))
        snapshot = post("/snapshots", json.loads(manifest.canonical_bytes))
        assert snapshot["sha256"] == manifest.sha256
        return snapshot

    filenames = ["04-change-user-email-type.sql", "01-drop-user-email.sql"]
    files = [{"path": name, "sql": (SHOPSPHERE_MIGRATIONS / name).read_bytes().decode("utf-8")}
             for name in filenames]
    with isolated_target() as (dsn, owner):
        original = capture(dsn)
        assert post("/baseline", {"snapshot_id": original["id"]})["baseline_snapshot_id"] == (
            original["id"]
        )
        bundle = post("/migrations", {"files": files})
        with psycopg.connect(owner, autocommit=True) as connection:
            connection.execute(files[0]["sql"])
            typed = capture(dsn)
            connection.execute(files[1]["sql"])
            dropped = capture(dsn)

    environment_url = (f"{API}/projects/{inventory.project_id}/environments/"
                       f"{inventory.environment_id}")
    assert client.get(environment_url).json()["baseline_snapshot_id"] == original["id"]
    assert post("/baseline", {"snapshot_id": typed["id"]})["baseline_snapshot_id"] == typed["id"]
    baseline_url = f"{API}/snapshots/{original['id']}"
    original_detail = client.get(baseline_url).json()
    assert original_detail["sha256"] == original["sha256"] != typed["sha256"]
    assert canonicalize_manifest(json.dumps(original_detail["manifest"]).encode()).sha256 == (
        original["sha256"]
    )
    for candidate, operation in ((typed, "changed"), (dropped, "removed")):
        response = client.get(baseline_url + "/diff", params={"to": candidate["id"]})
        assert response.status_code == 200
        diff = response.json()
        assert diff["baseline_id"] == original["id"] and diff["candidate_id"] == candidate["id"]
        email, = (change for change in diff["changes"] if change["object_type"] == "column"
                  and change["table"] == "users" and change["name"] == "email")
        assert email["operation"] == operation and email["before"]["type"] == "text"
        if operation == "changed":
            assert email["changed_fields"] == ["type"] and email["after"]["type"] == "bytea"

    preserved_bundle = client.get(f"{API}/migrations/{bundle['id']}").json()
    assert preserved_bundle["sha256"] == bundle["sha256"]
    assert preserved_bundle["files"] == [
        {**file, "sequence": index, "sha256": sha256(file["sql"].encode()).hexdigest()}
        for index, file in enumerate(files, 1)
    ]
    with Session(engine) as db:
        stored = list(db.scalars(select(MigrationFile).where(
            MigrationFile.migration_id == UUID(bundle["id"]),
        )))
        projected = project_migration(stored, original_detail["manifest"])
    assert projected.complete
    assert [item.kind for item in projected.operations] == ["alter_column_type", "drop_column"]
    assert [item.source.path for item in projected.operations] == filenames
    assert projected.operations[0].data_type == "bytea"
    assert projected.operations[0].has_expression
    assert projected.operations[1].original == ObjectKey("public", "users", "column", "email")
    projected_users = next(table for table in projected.tables if table.name == "users")
    assert "email" not in {column.name for column in projected_users.columns}


def test_parser_extracts_each_real_shopsphere_migration(target):
    dsn, _ = target
    captured = run_collector(dsn, "public")
    assert captured.returncode == 0, captured.stderr
    manifest = json.loads(canonicalize_manifest(captured.stdout.encode()).canonical_bytes)
    for filename, kind, column, new_value in (
        ("01-drop-user-email.sql", "drop_column", "email", None),
        ("02-rename-user-email.sql", "rename_column", "email", "email_address"),
        ("03-add-nullable-nickname.sql", "add_column", "nickname", None),
        ("04-change-user-email-type.sql", "alter_column_type", "email", "bytea"),
        ("05-create-user-directory-view.sql", "unsupported", "user_directory", None),
    ):
        raw = (SHOPSPHERE_MIGRATIONS / filename).read_bytes()
        migration = MigrationFile(
            sequence=1, path=filename, sql_text=raw.decode(), sha256=sha256(raw).hexdigest(),
        )
        result = project_migration([migration], manifest)
        operation, = result.operations
        assert operation.source.path == filename
        assert operation.source.statement_index == 1
        assert (operation.kind, operation.target.name) == (kind, column)
        assert (operation.new_name or operation.data_type) == new_value
        assert result.complete == (kind != "unsupported")
        if kind == "unsupported":
            assert operation.reason == "unsupported_view"


def test_rules_reconcile_shopsphere_drop_and_rename_with_ingested_evidence(
    client, seed_inventory, target,
):
    admin = register(client, "rules")
    inventory = seed_inventory(admin)
    scope = f"{API}/environments/{inventory.environment_id}"
    deployments = scope + "/deployments"
    services = f"{API}/projects/{inventory.project_id}/services"

    def post(path, body, expected=201):
        response = client.post(path, json=body, headers=browser_headers(client))
        assert response.status_code == expected, response.text
        return response.json()

    dsn, _ = target
    captured = run_collector(dsn, "public")
    assert captured.returncode == 0, captured.stderr
    manifest = json.loads(canonicalize_manifest(captured.stdout.encode()).canonical_bytes)
    snapshot = post(scope + "/snapshots", manifest)
    post(scope + "/baseline", {"snapshot_id": snapshot["id"]}, expected=200)
    post(deployments, {"action": "retire", "deployment_id": inventory.deployment_id}, expected=200)

    def send(token, version, columns, *, unresolved=False):
        at = datetime.now(UTC).isoformat()
        observations = [{
            "schema": "public", "table": "users", "column": column,
            "operation": "SELECT", "kind": "column" if column else "relation",
            "count": 1, "observed_at": at,
        } for column in columns]
        response = client.post(f"{API}/telemetry/query-batches", json={
            "batch_id": str(uuid4()), "sent_at": at, "version": version,
            "snapshot_sha256": snapshot["sha256"], "observations": observations,
            "coverage": {
                "seen": 1, "dropped": 0, "unresolved": int(unresolved),
                "gaps": {"ambiguous_column": 1} if unresolved else {},
            },
        }, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200, response.text

    credentials = {}
    queries = {"user": ("email",), "order": ("email", "id"), "payment": ("", "id")}
    for name, columns in queries.items():
        service_id = inventory.service_id if name == "payment" else post(
            services, {"slug": name},
        )["id"]
        version = f"{name}-v1"
        post(deployments, {"action": "deploy", "service_id": service_id, "version": version})
        credential = post(
            f"{API}/services/{service_id}/telemetry-tokens",
            {"environment_id": inventory.environment_id},
        )["token"]
        credentials[version] = credential
        send(credential, version, columns)

    def evidence():
        response = client.get(scope + "/dependencies")
        assert response.status_code == 200, response.text
        view = DependencyExplorer.model_validate_json(response.content)
        assert view.next_cursor is None
        return view

    observed = evidence()
    assert observed.coverage.status == "OBSERVED"
    send(credentials["payment-v1"], "payment-v1", (), unresolved=True)
    incomplete = evidence()
    assert incomplete.coverage.reasons == ["unresolved_queries"]
    for filename in ("01-drop-user-email.sql", "02-rename-user-email.sql"):
        raw = (SHOPSPHERE_MIGRATIONS / filename).read_bytes()
        migration = MigrationFile(
            sequence=1, path=filename, sql_text=raw.decode(), sha256=sha256(raw).hexdigest(),
        )
        projection = project_migration([migration], manifest)
        for view in (observed, incomplete):
            finding, = evaluate_rules(projection, view.coverage, view.items).findings
            assert finding.severity == Severity.HIGH
            assert finding.coverage.status == view.coverage.status
            assert {row.version for row in finding.affected_versions} == {"user-v1", "order-v1"}
            assert finding.source.path == filename and finding.remediation
