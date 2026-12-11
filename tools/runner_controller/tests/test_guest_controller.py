import json
import os
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from time import monotonic, sleep
from uuid import uuid4

import pytest

from infra.deploy.rehearsal_guest import docker_run_args
from tools.runner_controller import controller
from tools.runner_controller.guest.smoke import docker, verify_isolation
from tools.runner_controller.runtime import Guest
from tools.runner_controller.tests.test_controller import CONFIG, broker, lease_payload

IMAGE = os.getenv("TEST_REHEARSAL_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="TEST_REHEARSAL_IMAGE is required for Docker")


@pytest.fixture(scope="module")
def baseline():
    recipe = controller.RECIPES["shopsphere-v1"]
    guest = Guest(f"mg-fixture-check-{uuid4().hex}", monotonic() + 30)
    try:
        assert guest.command(docker_run_args(IMAGE, name=guest.name)).returncode == 0
        guest.ready()
        guest.trusted_sql((controller._ROOT / recipe.bootstrap_path).read_bytes())
        manifest = guest.manifest()
        assert {table["name"] for table in manifest["schemas"][0]["tables"]} == {
            "users", "orders", "payments",
        }
        return manifest
    finally:
        guest.remove()


@pytest.mark.parametrize("case", ["pass", "drop", "baseline_mismatch", "sql_error", "lock_timeout"])
def test_controller_bootstraps_rehearses_and_removes_real_guest(monkeypatch, baseline, case):
    config = controller.Config(CONFIG.origin, CONFIG.token, CONFIG.environment_id, IMAGE)
    recipe = controller.RECIPES["shopsphere-v1"]
    seed = (controller._ROOT / recipe.bootstrap_path).read_bytes()
    if case == "drop":
        drop_email = "ALTER TABLE public.users DROP COLUMN email;"
        lease = lease_payload(baseline, config=config, sql=drop_email)
    else:
        lease = lease_payload(baseline, config=config)
    if case == "sql_error":
        sql = "ALTER TABLE public.users\nDROP COLUMN id RESTRICT;"
        lease["files"].append({
            "sequence": 2, "path": "02-drop.sql", "sql_text": sql,
            "sha256": sha256(sql.encode()).hexdigest(),
        })
    receipts = []
    original = Guest.sql
    migrations = []
    monkeypatch.setenv("RUNNER_TOKEN", config.token)

    def observe(guest, mode, data):
        if mode != "migrate":
            result = original(guest, mode, data)
            if case == "baseline_mismatch" and mode == "bootstrap" and data == seed:
                assert result.returncode == 0, result.stderr
                drift = original(guest, mode, b"ALTER TABLE public.users ADD COLUMN drift text;")
                assert drift.returncode == 0, drift.stderr
            return result
        migrations.append(guest.name)
        if case == "lock_timeout":
            return _migrate_with_held_lock(guest, original, data)
        if case != "pass":
            return original(guest, mode, data)

        verify_isolation(guest.name)
        [inspected] = json.loads(docker("inspect", guest.name).stdout)
        labels = inspected["Config"]["Labels"]
        assert labels["com.migrationguard.kind"] == "rehearsal"
        assert labels["com.migrationguard.sandbox-run"] == lease["sandbox_run_id"]
        assert labels["com.migrationguard.lease"] == lease["lease_id"]
        assert all(config.token not in entry for entry in inspected["Config"]["Env"])
        identity = original(guest, "migrate", b"SELECT current_user, inet_server_addr() IS NULL;")
        assert identity.returncode == 0 and identity.stdout.strip() == b"rehearsal|t"
        forbidden = b"ALTER TABLE public.orders ADD COLUMN disallowed text;"
        denied = original(guest, "migrate", forbidden)
        assert denied.returncode == 3
        seeded = original(guest, "bootstrap", b"SELECT count(*) FROM public.users;")
        assert seeded.returncode == 0 and seeded.stdout.strip() == b"3"
        result = original(guest, mode, data)
        column = original(guest, "bootstrap", b"""
            SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public'
              AND table_name = 'users' AND column_name = 'note';
        """)
        assert column.returncode == 0 and column.stdout.strip() == b"1", result.stderr
        return result

    monkeypatch.setattr(Guest, "sql", observe)
    with broker(lease, receipts, config=config) as client:
        assert controller.run_once(client, config)
    [receipt] = receipts
    result = receipt["result"]
    assert 0 <= result["duration_ms"] <= 60000
    assert len(migrations) == (0 if case == "baseline_mismatch" else 1)
    running = docker("ps", "-aq", "--filter", f"label=com.migrationguard.lease={lease['lease_id']}")
    assert not running.stdout.strip()

    if case == "baseline_mismatch":
        assert result["status"] == "ERROR" and result["error_code"] == "baseline_mismatch"
        assert result["baseline_schema_sha256"] != lease["baseline_sha256"]
        assert "final_schema_sha256" not in result and "schema_diff" not in result
        return

    assert result.get("baseline_schema_sha256") == lease["baseline_sha256"], result
    if case in {"sql_error", "lock_timeout"}:
        expected = ("2BP01", 2) if case == "sql_error" else ("55P03", 1)
        assert result["status"] == "FAILED" and result["error_code"] == case
        assert (result["sqlstate"], result["file_sequence"]) == expected
        assert result["statement_index"] == 1
        assert result["final_schema_sha256"] == lease["baseline_sha256"]
        assert result["schema_diff"] == {"total_changes": 0, "changes": []}
        assert "DROP COLUMN" not in json.dumps(result) and "psql:" not in json.dumps(result)
        return

    assert result["status"] == "PASSED" and "error_code" not in result
    assert result["invariants"] == {
        "schema_matches": True, "fixture_integrity": True, "row_count_preserved": True,
    }
    assert result["final_schema_sha256"] != lease["baseline_sha256"]
    change = ("note", "added") if case == "pass" else ("email", "removed")
    assert any(
        (item["name"], item["operation"]) == change and item["object_type"] == "column"
        for item in result["schema_diff"]["changes"]
    )


def _migrate_with_held_lock(guest, sql, bundle):
    lock = b"LOCK TABLE public.users IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(15);"
    blocker = b"""
        SELECT pid FROM pg_locks WHERE relation = 'public.users'::regclass
          AND mode = 'AccessExclusiveLock' AND granted AND pid <> pg_backend_pid()
    """
    with ThreadPoolExecutor(max_workers=1) as executor:
        waiting = executor.submit(sql, guest, "bootstrap", lock)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            detected = sql(guest, "bootstrap", blocker + b";")
            assert detected.returncode == 0, detected.stderr
            if detected.stdout.strip():
                break
            sleep(0.1)
        else:
            pytest.fail("Test session did not acquire the target lock")
        try:
            started = monotonic()
            result = sql(guest, "migrate", bundle)
            assert monotonic() - started >= 2
            return result
        finally:
            released = sql(guest, "bootstrap", b"SELECT pg_cancel_backend(pid) FROM (" +
                           blocker + b") AS holder;")
            assert released.returncode == 0
            waiting.result()


def test_failed_invariant_data_is_absent_from_the_next_attempt(monkeypatch, baseline):
    config = controller.Config(CONFIG.origin, CONFIG.token, CONFIG.environment_id, IMAGE)
    first = lease_payload(baseline, config=config)
    receipts = []
    guests = []
    original = Guest.sql

    def observe(guest, mode, data):
        result = original(guest, mode, data)
        if mode != "migrate":
            return result
        assert result.returncode == 0, result.stderr
        guests.append(guest.name)
        seed_count = original(guest, "bootstrap", b"SELECT count(*) FROM public.users;")
        assert seed_count.returncode == 0 and seed_count.stdout.strip() == b"3"
        if len(guests) == 1:
            changed = original(guest, "bootstrap", b"""
                INSERT INTO public.users (email, display_name)
                VALUES ('runner-fixture@example.test', 'Temporary runner fixture');
            """)
            assert changed.returncode == 0, changed.stderr
        return result

    monkeypatch.setattr(Guest, "sql", observe)
    for attempt in (1, 2):
        lease = first if attempt == 1 else lease_payload(baseline, config=config) | {
            "job_id": first["job_id"], "attempt": attempt,
        }
        with broker(lease, receipts, config=config) as client:
            assert controller.run_once(client, config)
        filter_arg = f"label=com.migrationguard.lease={lease['lease_id']}"
        assert not docker("ps", "-aq", "--filter", filter_arg).stdout.strip()

    assert len(set(guests)) == 2
    failed, recovered = [receipt["result"] for receipt in receipts]
    assert (failed["status"], failed["error_code"]) == ("FAILED", "invariant_failed")
    assert failed["invariants"]["row_count_preserved"] is False
    assert recovered["status"] == "PASSED" and all(recovered["invariants"].values())
    assert recovered["baseline_schema_sha256"] == first["baseline_sha256"]
    assert recovered["final_schema_sha256"] == failed["final_schema_sha256"]
