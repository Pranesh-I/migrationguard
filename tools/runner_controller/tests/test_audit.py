import os
import sys
from contextlib import nullcontext

import pytest

from tools.runner_controller import audit, controller
from tools.runner_controller.tests.test_controller import CONFIG

ROOTLESS = {
    "SecurityOptions": ["name=rootless", "name=seccomp,profile=builtin"],
    "CgroupDriver": "systemd", "CgroupVersion": "2",
}


@pytest.mark.parametrize("bad", [
    {"SecurityOptions": ["name=seccomp,profile=builtin"]},
    {"SecurityOptions": ["name=rootless"]},
    {"CgroupDriver": "none"},
    {"CgroupVersion": "1"},
])
def test_audit_refuses_unqualified_engine(bad):
    audit.verify_engine(ROOTLESS)
    with pytest.raises(audit.AuditError):
        audit.verify_engine(ROOTLESS | bad)


@pytest.mark.parametrize("index,value", [
    (0, 1024**3), (1, 512 * 1024**2), (2, 256), (3, b"max 100000"), (4, 512 * 1024**2),
])
def test_audit_checks_effective_guest_limits(index, value):
    caps = [512 * 1024**2, 0, 128, b"100000 100000", 256 * 1024**2]
    audit.verify_limits(*caps)
    caps[index] = value
    with pytest.raises(audit.AuditError):
        audit.verify_limits(*caps)


def test_platform_prohibits_docker_socket_and_daemon_configuration():
    platform = {"Config": {"Env": []}, "HostConfig": {"Privileged": False}, "Mounts": []}
    audit.verify_platform_container(platform, "worker")
    with pytest.raises(audit.AuditError):
        audit.verify_platform_container(platform | {
            "Mounts": [{"Type": "bind", "Destination": "/var/run/docker.sock"}],
        }, "worker")
    with pytest.raises(audit.AuditError):
        audit.verify_platform_container(platform | {
            "Config": {"Env": ["DOCKER_HOST=tcp://daemon.invalid:2375"]},
        }, "worker")


@pytest.mark.skipif(sys.platform != "linux", reason="Runner account lock requires Linux flock")
def test_one_controller_slot_and_release(monkeypatch, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("Controller slot requires an unprivileged account")
    tmp_path.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    with audit.controller_slot():
        with pytest.raises(audit.AuditError, match="already in use"), audit.controller_slot():
            pytest.fail("Controller slots overlapped")
    with audit.controller_slot():
        pass


@pytest.mark.parametrize("rejected_check", ["verify_runner_engine", "audit_guest"])
def test_controller_never_opens_broker_when_deployment_audit_fails(monkeypatch, rejected_check):
    monkeypatch.setattr(controller.Config, "from_env", lambda: CONFIG)
    monkeypatch.setattr(controller, "controller_slot", nullcontext)
    monkeypatch.setattr(controller, "wait_for_clean_runtime", lambda: None)
    monkeypatch.setattr(controller, "verify_runner_engine", lambda: None)

    def refuse(*_):
        raise audit.AuditError("Required control failed")

    monkeypatch.setattr(controller, rejected_check, refuse)
    monkeypatch.setattr(controller, "broker_client", lambda _: pytest.fail("Broker was opened"))
    assert controller.main() == 1


@pytest.mark.skipif(not os.getenv("TEST_REHEARSAL_IMAGE"), reason="Requires a local Docker guest")
def test_audit_guest_runs_effective_checks_and_cleans_up():
    audit.audit_guest(os.environ["TEST_REHEARSAL_IMAGE"])
