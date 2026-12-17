import os
import ssl
from dataclasses import replace
from pathlib import Path

import pytest

from tools.runner_controller import audit, controller
from tools.runner_controller.tests.test_controller import CONFIG


def platform(mount):
    return {"Config": {"Env": []}, "HostConfig": {"Privileged": False}, "Mounts": [mount]}


def test_web_tls_mounts_are_read_only_regular_files(tmp_path):
    cert = tmp_path / "certificate"
    cert.write_text("public certificate fixture")
    mount = {"Type": "bind", "Source": str(cert), "Destination": "/run/secrets/tls_cert",
             "RW": False}
    audit.verify_platform_container(platform(mount), "web")
    for damage in ({"RW": True}, {"Destination": "/var/run/docker.sock"},
                   {"Source": str(tmp_path)}):
        with pytest.raises(audit.AuditError):
            audit.verify_platform_container(platform(mount | damage), "web")
    with pytest.raises(audit.AuditError):
        audit.verify_platform_container(platform(mount), "worker")


def test_web_proxy_template_must_match_reviewed_source(tmp_path):
    source = Path(__file__).resolve().parents[3] / "infra/deploy/https.conf.template"
    mount = {"Type": "bind", "Source": str(source),
             "Destination": "/etc/nginx/templates/default.conf.template", "RW": False}
    audit.verify_platform_container(platform(mount), "web")
    changed = tmp_path / "changed.conf"
    changed.write_text("unreviewed config")
    with pytest.raises(audit.AuditError, match="config differs"):
        audit.verify_platform_container(platform(mount | {"Source": str(changed)}), "web")


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode checks run on the actual Linux host")
def test_web_private_key_must_have_restricted_permissions(tmp_path):
    key = tmp_path / "server.key"
    key.write_text("private fixture")
    key.chmod(0o600)
    mount = {"Type": "bind", "Source": str(key), "Destination": "/run/secrets/tls_key",
             "RW": False}
    audit.verify_platform_container(platform(mount), "web")
    key.chmod(0o644)
    with pytest.raises(audit.AuditError, match="permissions"):
        audit.verify_platform_container(platform(mount), "web")


def test_explicit_ca_keeps_certificate_and_hostname_verification(monkeypatch):
    calls = []
    context = ssl.create_default_context()
    monkeypatch.setattr(controller.ssl, "create_default_context",
                        lambda *, cafile: calls.append(cafile) or context)
    monkeypatch.setattr(controller.httpx, "Client", lambda **kwargs: kwargs)
    options = controller.broker_client(replace(CONFIG, ca_file="/trusted/ca.crt"))
    assert calls == ["/trusted/ca.crt"]
    assert options["verify"].verify_mode == ssl.CERT_REQUIRED
    assert options["verify"].check_hostname
    assert not options["trust_env"] and not options["follow_redirects"]


def test_invalid_ca_never_disables_tls(tmp_path):
    invalid = tmp_path / "not-a-certificate"
    invalid.write_text("invalid public CA")
    with pytest.raises(ssl.SSLError):
        controller.broker_client(replace(CONFIG, ca_file=str(invalid)))
