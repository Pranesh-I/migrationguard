"""Walk the ShopSphere staged rename on real PostgreSQL, following its steps.json plan.

Every step runs against a disposable target database. Before each step, the real
collector captures the schema it will be analyzed against.
"""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

import psycopg
import pytest
from psycopg import errors

from app.analysis.parser import project_migration
from app.analysis.rules import Severity, evaluate_rules
from app.analysis.schema import canonicalize_manifest
from app.analysis.verdict import RehearsalStatus, evaluate_verdict
from app.api.schemas.dependencies import CoverageSummary, ObservedDependency
from app.db.models import MigrationFile
from tests.integration.test_schema_collector import ROOT, isolated_target, run_collector

pytestmark = pytest.mark.integration
DEMO = ROOT / "demo/shopsphere"
FIXTURES = DEMO / "fixtures/staged-rename"
PLAN = json.loads((FIXTURES / "steps.json").read_text(encoding="utf-8"))["steps"]
VERSIONS = json.loads((FIXTURES / "versions.json").read_text(encoding="utf-8"))["versions"]
SERVICES = {"user": UUID(int=1), "order": UUID(int=2), "payment": UUID(int=3)}
NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)
EXTRA_USERS = 1200  # More than two backfill batches of 500.


def _read(db, version, user_id):
    row = db.execute(VERSIONS[version]["reads"]["sql"], {"id": user_id}).fetchone()
    return row[1] if version.startswith(("order", "payment")) else row[0]


def _insert(db, version, email):
    sql = VERSIONS[version]["insert"]
    return db.execute(sql, {"email": email, "display_name": "Fixture"}).fetchone()[0]


def _update(db, version, user_id, email):
    db.execute(VERSIONS[version]["update"], {"id": user_id, "email": email})


def _invariants(db):
    row = db.execute((FIXTURES / "invariants.sql").read_text(encoding="utf-8")).fetchone()
    return dict(zip(
        ("total", "missing", "unsynchronized", "duplicates"), row, strict=True,
    ))


def _backfill(db):
    batches, sql = [], (FIXTURES / "backfill-batch.sql").read_text(encoding="utf-8")
    while updated := db.execute(sql).rowcount:
        batches.append(updated)
    return batches


def _evidence(active, retired=()):
    """Observed reads for each version, as telemetry would report them."""
    def observed(version, status, reason):
        spec = VERSIONS[version]
        return ObservedDependency.model_validate({
            "service_id": SERVICES[spec["service"]], "version": version,
            "schema_name": "public", "table_name": "users",
            "column_name": spec["reads"]["column"], "operation": "SELECT", "kind": "column",
            "snapshot_sha256": "5" * 64, "first_observed_at": NOW - timedelta(days=2),
            "last_observed_at": NOW - timedelta(minutes=5), "count": 40,
            "status": status, "reason": reason,
        })

    return [observed(v, "current", None) for v in active] + [
        observed(v, "historical", "retired_version") for v in retired
    ]


def _analyze(collector_dsn, step, evidence):
    captured = run_collector(collector_dsn, "public")
    assert captured.returncode == 0, captured.stderr
    manifest = json.loads(canonicalize_manifest(captured.stdout.encode()).canonical_bytes)
    raw = (DEMO / step["migration"]).read_bytes()
    migration = MigrationFile(
        sequence=1, path=step["migration"], sql_text=raw.decode(),
        sha256=sha256(raw).hexdigest(),
    )
    projection = project_migration([migration], manifest)
    coverage = CoverageSummary(status="OBSERVED", reasons=[], versions=[])
    rules = evaluate_rules(projection, coverage, evidence)
    decision = evaluate_verdict(
        rules, baseline_matches=True, projection_complete=projection.complete,
        rehearsal=RehearsalStatus.PASSED,
    )
    expected = step["expected_analysis"]
    assert decision.max_severity == expected["max_severity"]
    assert decision.verdict == expected["verdict_with_passed_rehearsal"]
    assert [
        {"statement_index": f.source.statement_index, "rule_id": f.rule_id,
         "severity": f.severity}
        for f in rules.findings
    ] == expected["findings"]
    return rules


def _apply(db, step):
    db.execute((DEMO / step["migration"]).read_text(encoding="utf-8"))


def test_plan_describes_each_stage_and_every_version_exists():
    assert [step["name"] for step in PLAN] == [
        "expand", "dual-write and backfill", "reader switch", "contract",
    ]
    for step in PLAN:
        assert (DEMO / step["migration"]).is_file()
        assert set(step["active_versions"]) | set(step.get("retired_versions", ())) <= set(VERSIONS)
        assert step["exit_criteria"]
    assert len(PLAN[-1]["removal_review"]) >= 5


def test_staged_rename_keeps_old_and_new_reads_working_until_contract(record_property):
    expand, dual_write, switch, contract = PLAN
    with isolated_target() as (collector, owner), psycopg.connect(owner, autocommit=True) as db:
        db.execute("DROP VIEW public.directory")
        users = [row[0] for row in db.execute("SELECT id FROM public.users ORDER BY id")]
        original = {user: _read(db, "user-v1", user) for user in users}

        # 1. Expand. v1 is untouched. The new column has no data yet, so v2 cannot ship.
        rules = _analyze(collector, expand, _evidence(expand["active_versions"]))
        assert not any(f.reasons for f in rules.findings), "no row-shape dependency"
        _apply(db, expand)
        assert {user: _read(db, "user-v1", user) for user in users} == original
        _update(db, "user-v1", users[0], "avery.v1@example.test")
        db.execute(
            "INSERT INTO public.users (email, display_name) "
            "SELECT 'bulk-' || n || '@example.test', 'Bulk' FROM generate_series(1, %s) AS n",
            (EXTRA_USERS,),
        )
        assert _read(db, "user-v2", users[0]) is None
        expand_missing = _invariants(db)["missing"]
        assert expand_missing == len(users) + EXTRA_USERS

        # 2. Dual write and backfill. Each writer version keeps both columns equal.
        _analyze(collector, dual_write, _evidence(dual_write["active_versions"]))
        _apply(db, dual_write)
        old_writer = _insert(db, "user-v1", "new.v1@example.test")
        new_writer = _insert(db, "user-v2", "new.v2@example.test")
        assert _read(db, "user-v2", old_writer) == "new.v1@example.test"
        assert _read(db, "user-v1", new_writer) == "new.v2@example.test"
        # An old writer holds a row lock while the separate backfill transaction runs.
        # SKIP LOCKED must make progress, while the trigger synchronizes the writer's row.
        with psycopg.connect(owner) as overlapping_writer:
            _update(overlapping_writer, "user-v1", users[0], "during.backfill@example.test")
            first_batch = db.execute((FIXTURES / "backfill-batch.sql").read_text(
                encoding="utf-8",
            )).rowcount
            assert first_batch == 500
            assert _read(db, "user-v2", users[0]) is None
        assert _read(db, "user-v2", users[0]) == "during.backfill@example.test"
        batches = [first_batch, *_backfill(db)]
        assert len(batches) >= 3 and max(batches) <= 500, "bounded, resumable batches"
        assert _backfill(db) == [], "a finished backfill is a no-op"
        # Concurrent writes after the backfill stay synchronized in both directions.
        _update(db, "user-v1", users[1], "jordan.v1@example.test")
        _update(db, "user-v2", users[2], "taylor.v2@example.test")
        with pytest.raises(errors.CheckViolation):
            db.execute(
                "INSERT INTO public.users (email, email_address, display_name) "
                "VALUES ('a@example.test', 'b@example.test', 'Conflict')",
            )
        invariants = _invariants(db)
        assert invariants | {"total": 0} == {
            "total": 0, "missing": 0, "unsynchronized": 0, "duplicates": 0,
        }

        # 3. Reader switch. Old and new readers coexist and agree for every user.
        _analyze(collector, switch, _evidence(switch["active_versions"]))
        _apply(db, switch)
        all_users = [row[0] for row in db.execute("SELECT id FROM public.users ORDER BY id")]
        assert len(all_users) == invariants["total"]
        order_users = [row[0] for row in db.execute(
            "SELECT DISTINCT user_id FROM public.orders ORDER BY user_id",
        )]
        payment_users = [row[0] for row in db.execute(
            "SELECT DISTINCT o.user_id FROM public.payments p JOIN public.orders o "
            "ON o.id = p.order_id ORDER BY o.user_id",
        )]
        for user in all_users:
            assert _read(db, "user-v1", user) == _read(db, "user-v2", user)
        for user in order_users:
            assert _read(db, "order-v1", user) == _read(db, "order-v2", user)
        for user in payment_users:
            assert _read(db, "payment-v1", user) == user
        # Rollback window: a redeployed v1 writer still works and stays in sync.
        _update(db, "user-v1", users[0], "avery.rollback@example.test")
        assert _read(db, "order-v2", users[0]) == "avery.rollback@example.test"
        with pytest.raises(errors.NotNullViolation):
            db.execute("UPDATE public.users SET email = NULL WHERE id = %s", (users[0],))
        switch_invariants = _invariants(db)
        assert switch_invariants == invariants

        # 4. Contract. Analysis against the expanded schema separates retired and active users.
        premature = _analyze(collector, contract, _evidence(switch["active_versions"]))
        reviewed = _analyze(collector, contract, _evidence(
            contract["active_versions"], contract["retired_versions"],
        ))
        expected = contract["expected_analysis"]
        drop, = (f for f in premature.findings if f.rule_id == "schema.drop_column")
        premature_affected = [v.version for v in drop.affected_versions]
        assert premature_affected == expected["premature_drop_affected_versions"]
        drop, = (f for f in reviewed.findings if f.rule_id == "schema.drop_column")
        assert drop.severity == Severity.HIGH
        reviewed_affected = [v.version for v in drop.affected_versions]
        reviewed_historical = [v.version for v in drop.historical_evidence]
        assert reviewed_affected == expected["drop_column_affected_versions"]
        assert reviewed_historical == expected["drop_column_historical_versions"]
        _apply(db, contract)
        for version in ("user-v2", "order-v2", "payment-v1"):
            assert _read(db, version, users[0]) is not None
        assert _insert(db, "user-v2", "after.contract@example.test")
        # email's UNIQUE guarantee went with it, so email_address must now enforce its own.
        with pytest.raises(errors.UniqueViolation):
            _insert(db, "user-v2", "after.contract@example.test")
        for version in ("user-v1", "order-v1"):
            with pytest.raises(errors.UndefinedColumn):
                _read(db, version, users[0])
        with pytest.raises(errors.UndefinedColumn):
            _insert(db, "user-v1", "too.late@example.test")

        record_property("staged_rename_evidence", json.dumps({
            "expand": {
                "verdict": expand["expected_analysis"]["verdict_with_passed_rehearsal"],
                "existing_rows_unchanged": len(users),
                "initial_missing_values": expand_missing,
            },
            "dual_write_and_backfill": {
                "verdict": dual_write["expected_analysis"]["verdict_with_passed_rehearsal"],
                "batches": batches,
                "catchup_rows": 0,
                "old_and_new_writers_synchronized": True,
                "overlapping_writer_synchronized": True,
                "backfill_progress_while_writer_locked_row": first_batch,
                "divergent_write_rejected": True,
                "invariants": invariants,
            },
            "reader_switch": {
                "verdict": switch["expected_analysis"]["verdict_with_passed_rehearsal"],
                "user_readers_match": len(all_users),
                "order_readers_match": len(order_users),
                "payment_id_checks": len(payment_users),
                "rollback_writer_passed": True,
                "invariants": switch_invariants,
            },
            "contract": {
                "verdict": expected["verdict_with_passed_rehearsal"],
                "premature_affected_versions": premature_affected,
                "reviewed_affected_versions": reviewed_affected,
                "reviewed_historical_versions": reviewed_historical,
                "v2_and_payment_passed": True,
                "v1_read_and_write_rejected": True,
                "duplicate_value_rejected": True,
                "reviewer_requirements": contract["removal_review"],
            },
        }, sort_keys=True))
