import json
import os
import runpy
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parents[1]
prepare = runpy.run_path(str(ROOT / "prepare-secrets.py"))
monitor = runpy.run_path(str(ROOT / "monitor-host.py"))


@pytest.fixture
def inputs(tmp_path):
    source = tmp_path / "original.env"
    source.write_text("PLATFORM_HOST=staging.migrationguard.test\n"
                      + "\n".join(f"PLATFORM_{role}_PASSWORD={number * 48}"
                                  for role, number in (("ADMIN", "a"), ("RUNTIME", "b"),
                                                       ("MIGRATION", "c"))) + "\n")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    record = {"environment": "staging", "app_id": 123,
              "private_key": key.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()).decode(),
              "webhook_secret": "synthetic-webhook-fixture-value-12345"}
    github = tmp_path / "github.json"
    github.write_text(json.dumps(record))
    github.chmod(0o600)
    return source, github, tmp_path / "secrets"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() != 0,
                    reason="Permission checks run as the actual platform administrator")
def test_prepare_preserves_db_roles_and_reuses_redis_credential(inputs):
    source, github, output = inputs
    result = prepare["prepare"]("staging", source, github, output)
    before = prepare["read_env"](output / "platform.env")
    inodes = {name: (output / name).stat().st_ino
              for name in ("platform.env", "github-app.pem", "redis.conf")}
    assert before["PLATFORM_RUNTIME_PASSWORD"] == "b" * 48
    assert len(before["REDIS_PASSWORD"]) == 64
    prepare["prepare"]("staging", source, github, output)
    assert prepare["read_env"](output / "platform.env") == before
    assert all((output / name).stat().st_ino == inode for name, inode in inodes.items())
    assert result["redis_authentication"] and before["REDIS_PASSWORD"] not in json.dumps(result)
    assert output.stat().st_mode & 0o777 == 0o700
    for name, uid in (("platform.env", 0), ("github-app.pem", 10001), ("redis.conf", 999)):
        assert (output / name).stat().st_uid == uid
        assert (output / name).stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name != "posix" or os.geteuid() != 0,
                    reason="Run on the actual platform administrator")
def test_broker_preparation_does_not_invent_missing_github_credentials(inputs):
    source, _, output = inputs
    result = prepare["prepare"]("staging", source, None, output)
    assert result["redis_authentication"] and not result["github_configured"]
    assert not (output / "github-app.pem").exists()
    assert "GITHUB_APP_ID" not in prepare["read_env"](output / "platform.env")


@pytest.mark.skipif(os.name != "posix", reason="POSIX private input checks")
@pytest.mark.parametrize("damage", ["permissions", "environment", "key"])
def test_prepare_rejects_unsafe_or_wrong_identity(inputs, damage):
    source, github, output = inputs
    if damage == "permissions":
        github.chmod(0o644)
    else:
        record = json.loads(github.read_text())
        record["environment" if damage == "environment" else "private_key"] = "invalid"
        github.write_text(json.dumps(record))
    with pytest.raises(ValueError):
        prepare["prepare"]("staging", source, github, output)
    assert not output.exists()


def test_environment_parser_rejects_duplicate_keys(tmp_path):
    source = tmp_path / "duplicate.env"
    source.write_text("REDIS_PASSWORD=first\nREDIS_PASSWORD=second\n")
    with pytest.raises(ValueError, match="duplicate"):
        prepare["read_env"](source)


def test_monitor_detects_missing_services_and_expiring_certificate(monkeypatch):
    checks = monitor["platform_checks"]
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.read.return_value = b'{"status":"ready","checks":{"postgresql":true,"redis":true}}'
    monkeypatch.setitem(checks.__globals__, "urlopen", lambda *args, **kwargs: response)

    def command(*args):
        if args[0] == "docker":
            return subprocess.CompletedProcess(args, 0, b"api\nweb\nredis\nplatform-db\nworker\n")
        return subprocess.CompletedProcess(args, 1 if args[0] == "openssl" else 0, b"")

    monkeypatch.setitem(checks.__globals__, "command", command)
    result = checks("mg-staging", "https://staging.migrationguard.test", "/public-certificate")
    assert result["https_dependencies"]
    assert not result["platform_services"] and not result["tls_valid_for_seven_days"]


def test_monitor_transport_failure_is_bounded_and_redacted(monkeypatch):
    checks = monitor["platform_checks"]

    def unavailable(*args, **kwargs):
        raise OSError("sensitive infrastructure detail")

    monkeypatch.setitem(checks.__globals__, "urlopen", unavailable)
    monkeypatch.setitem(checks.__globals__, "command",
                        lambda *args: subprocess.CompletedProcess(args, 1, b""))
    result = checks("mg-staging", "https://staging.migrationguard.test", "/public-certificate")
    assert not any(result.values()) and "sensitive" not in json.dumps(result)
