import json
import os
from copy import deepcopy
from time import monotonic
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


@pytest.mark.parametrize("mismatch", [False, True])
def test_controller_bootstraps_rehearses_and_removes_real_guest(monkeypatch, baseline, mismatch):
    config = controller.Config(CONFIG.origin, CONFIG.token, CONFIG.environment_id, IMAGE)
    pinned = deepcopy(baseline)
    if mismatch:
        pinned["schemas"][0]["tables"] = [
            table for table in pinned["schemas"][0]["tables"] if table["name"] != "orders"
        ]
    lease = lease_payload(pinned, config=config)
    receipts = []
    original = Guest.sql
    migrations = []
    monkeypatch.setenv("RUNNER_TOKEN", config.token)

    def observe(guest, mode, data):
        if mode != "migrate":
            return original(guest, mode, data)
        migrations.append(guest.name)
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
    assert receipt["result"]["status"] == ("ERROR" if mismatch else "PASSED")
    assert len(migrations) == (0 if mismatch else 1)
    running = docker("ps", "-aq", "--filter", f"label=com.migrationguard.lease={lease['lease_id']}")
    assert not running.stdout.strip()
