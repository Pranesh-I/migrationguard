import os

import pytest

from tools.runner_controller.audit import AuditError, verify_platform_container


@pytest.mark.skipif(os.name != "posix", reason="Linux secret permission checks")
@pytest.mark.parametrize("service,destination", [
    ("api", "/run/secrets/github_app_key"), ("redis", "/run/secrets/redis_config"),
])
def test_operational_secrets_are_private_readonly_regular_files(tmp_path, service, destination):
    source = tmp_path / "secret-fixture"
    source.write_text("synthetic fixture")
    source.chmod(0o600)
    mount = {"Type": "bind", "Source": str(source), "Destination": destination, "RW": False}
    container = {"Config": {"Env": []}, "HostConfig": {"Privileged": False}, "Mounts": [mount]}
    verify_platform_container(container, service)
    for damage in ({"RW": True}, {"Destination": "/var/run/docker.sock"}):
        with pytest.raises(AuditError):
            verify_platform_container(container | {"Mounts": [mount | damage]}, service)
    source.chmod(0o644)
    with pytest.raises(AuditError):
        verify_platform_container(container, service)
