import json
import os
import subprocess
import sys
from time import monotonic, sleep, time_ns

import pytest

from app.api.schemas.internal_runner import SandboxLease
from tools.runner_controller.cleanup import EXPIRY_LABEL, LEASE_LABEL
from tools.runner_controller.guest.smoke import docker
from tools.runner_controller.runtime import Guest, run_guest
from tools.runner_controller.tests.test_controller import CONFIG, lease_payload

IMAGE = os.getenv("TEST_REHEARSAL_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="TEST_REHEARSAL_IMAGE is required for Docker")

_CHILD = """
import sys
from pathlib import Path
from time import monotonic, sleep
from app.api.schemas.internal_runner import SandboxLease
from tools.runner_controller.runtime import Guest, run_guest

ready = Guest.ready
def restart_probe(guest):
    ready(guest)
    guest.trusted_sql(b"CREATE TABLE public.crash_probe (id integer);")
    Path(sys.argv[2]).write_text(guest.name, encoding="ascii")
    sleep(120)

Guest.ready = restart_probe
run_guest(SandboxLease.model_validate_json(sys.stdin.buffer.read()),
          sys.argv[1], b"", monotonic() + 35)
"""


def guests_for(lease_id):
    return docker("ps", "-aq", "--filter", f"label={LEASE_LABEL}={lease_id}").stdout.split()


def test_deadline_removes_real_guest_and_tmpfs(monkeypatch):
    lease = SandboxLease.model_validate_json(json.dumps(lease_payload(config=CONFIG)))
    original = Guest.ready
    started = []

    def force_deadline(guest):
        original(guest)
        started.append(guest.name)
        guest.deadline = monotonic() + 1
        guest.command(["docker", "exec", guest.name, "sleep", "15"])

    monkeypatch.setattr(Guest, "ready", force_deadline)
    with pytest.raises(subprocess.TimeoutExpired):
        run_guest(lease, IMAGE, b"", monotonic() + 40)
    assert len(started) == 1
    assert not guests_for(lease.lease_id)


def test_killed_controller_is_recovered_on_restart_and_timer_is_idempotent(tmp_path):
    lease = lease_payload()
    marker = tmp_path / "guest-ready"
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD, IMAGE, str(marker)],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        with child.stdin as stream:
            stream.write(json.dumps(lease).encode())
        deadline = monotonic() + 25
        while not marker.exists() and child.poll() is None and monotonic() < deadline:
            sleep(0.1)
        assert marker.exists(), "The child did not boot its temporary database"
        [guest_id] = guests_for(lease["lease_id"])
        [details] = json.loads(docker("inspect", guest_id).stdout)
        assert details["HostConfig"]["Tmpfs"]
        assert all(mount["Type"] == "tmpfs" for mount in details["Mounts"])
        assert int(details["Config"]["Labels"][EXPIRY_LABEL]) > time_ns() // 1_000_000

        child.kill()
        child.wait(timeout=10)
        assert guests_for(lease["lease_id"]) == [guest_id]
        subprocess.run(
            [sys.executable, "-c", (
                "from tools.runner_controller.controller import wait_for_clean_runtime;"
                "wait_for_clean_runtime()"
            )],
            check=True, timeout=50,
        )
        assert not guests_for(lease["lease_id"])
        assert docker("inspect", guest_id, check=False).returncode != 0
        sweep = subprocess.run(
            [sys.executable, "-m", "tools.runner_controller.cleanup"],
            check=True, timeout=25, capture_output=True,
        )
        assert b"Removed 0 expired" in sweep.stdout
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
        for guest_id in guests_for(lease["lease_id"]):
            docker("rm", "-f", guest_id, check=False)
