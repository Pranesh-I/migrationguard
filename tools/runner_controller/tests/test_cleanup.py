import json
import subprocess
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from tools.runner_controller import cleanup, controller
from tools.runner_controller.tests.test_controller import CONFIG, broker, lease_payload

NOW = 1_800_000_000_000


def container(identifier, *, expires=None, name=None):
    labels = {
        cleanup.KIND_LABEL: "rehearsal",
        cleanup.LEASE_LABEL: str(uuid4()),
        cleanup.SANDBOX_LABEL: str(uuid4()),
    }
    if expires is not None:
        labels[cleanup.EXPIRY_LABEL] = str(expires)
    return {
        "Id": identifier,
        "Name": name or f"/{cleanup.NAME_PREFIX}{uuid4().hex}",
        "Created": datetime.fromtimestamp((NOW - 70_000) / 1000, UTC).isoformat(),
        "Config": {"Labels": labels},
    }


def test_sweep_uses_full_ids_and_preserves_active_and_foreign_guests(monkeypatch):
    expired, active, foreign, legacy, vanished = [character * 64 for character in "abcde"]
    records = {
        expired: container(expired, expires=NOW),
        active: container(active, expires=NOW + 5000),
        foreign: container(foreign, expires=NOW - 5000, name="/other-postgres"),
        legacy: container(legacy),
    }
    removed = []
    monkeypatch.setattr(cleanup, "time_ns", lambda: NOW * 1_000_000)

    def command(args, *, timeout):
        assert 0 < timeout <= cleanup.COMMAND_TIMEOUT
        if args[1] == "ps":
            assert args[-1] == f"label={cleanup.KIND_LABEL}=rehearsal"
            found = "\n".join([*records, vanished]).encode()
            return subprocess.CompletedProcess(args, 0, found, b"")
        if args[1:3] == ["container", "inspect"]:
            record = records.get(args[-1])
            if record is None:
                return subprocess.CompletedProcess(args, 1, b"", b"No such container: test")
            return subprocess.CompletedProcess(args, 0, json.dumps([record]).encode(), b"")
        assert args[1:3] == ["rm", "--force"]
        removed.append(args[-1])
        records.pop(args[-1])
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(cleanup, "run_command", command)
    assert cleanup.sweep_expired() == cleanup.SweepResult(removed=2, active=1)
    assert removed == [expired, legacy]
    assert cleanup.sweep_expired() == cleanup.SweepResult(removed=0, active=1)


def test_remove_waits_for_concurrent_removal_or_reports_runtime_failure(monkeypatch):
    statuses = iter([
        b"removal of container is already in progress", b"No such container: guest",
        b"Docker daemon is unavailable",
    ])
    monkeypatch.setattr(cleanup, "sleep", lambda _: None)

    def command(args, *, timeout):
        assert 0 < timeout <= cleanup.COMMAND_TIMEOUT
        return subprocess.CompletedProcess(args, 1, b"", next(statuses))

    monkeypatch.setattr(cleanup, "run_command", command)
    cleanup.remove_guest("guest")
    with pytest.raises(cleanup.CleanupError):
        cleanup.remove_guest("guest")


def test_restart_waits_until_old_guest_is_gone(monkeypatch):
    results = iter([cleanup.SweepResult(removed=0, active=1), cleanup.SweepResult(1, 0)])
    delays = []
    monkeypatch.setattr(controller, "sweep_expired", lambda: next(results))
    monkeypatch.setattr(controller, "sleep", delays.append)
    controller.wait_for_clean_runtime()
    assert delays == [2]


@pytest.mark.parametrize(
    ("error", "code"), [
        (controller.GuestError("Runtime failed"), "retryable_infrastructure"),
        (cleanup.CleanupError("Removal failed"), "retryable_infrastructure"),
        (controller.GuestDeadline("Expired"), "wall_timeout"),
    ],
)
def test_reports_runtime_failures_under_the_current_lease(monkeypatch, error, code):
    def fail(*_):
        raise error

    monkeypatch.setattr(controller, "run_guest", fail)
    lease = lease_payload()
    receipts = []
    with broker(lease, receipts) as client:
        if isinstance(error, cleanup.CleanupError):
            with pytest.raises(cleanup.CleanupError):
                controller.run_once(client, CONFIG)
        else:
            assert controller.run_once(client, CONFIG)
    [receipt] = receipts
    assert receipt["lease_id"] == lease["lease_id"]
    assert receipt["result"]["status"] == "ERROR"
    assert receipt["result"]["error_code"] == code
