import base64
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

pytest.importorskip("fcntl", reason="Backup operation requires Linux")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
spec = importlib.util.spec_from_file_location(
    "backup", Path(__file__).resolve().parents[1] / "backup.py"
)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def fixture_backup(repository, key, *, age_days=0, environment="staging"):
    now = datetime.now(UTC) - timedelta(days=age_days)
    identifier = f"mg-{environment}-{now:%Y%m%dT%H%M%SZ}-{uuid4().hex}"
    folder = repository / identifier
    folder.mkdir(mode=0o700)
    archive = folder / "database.dump.age"
    archive.write_bytes(b"encrypted-fixture-only")
    archive.chmod(0o600)
    payload = {
        "version": 1,
        "backup_id": identifier,
        "environment": environment,
        "snapshot_at": now.isoformat(),
        "completed_at": now.isoformat(),
        "revision": "0016_github_check_outbox",
        "postgres_major": 16,
        "recipient": "age1" + "a" * 58,
        "sha256": backup.sha256(archive),
        "bytes": archive.stat().st_size,
        "backup_seconds": 1,
    }
    receipt = {
        "payload": payload,
        "signature": base64.b64encode(key.sign(backup.canonical(payload))).decode(),
    }
    path = folder / "receipt.json"
    path.write_text(json.dumps(receipt))
    path.chmod(0o600)
    return folder, receipt


@pytest.mark.parametrize("damage", [None, "ciphertext", "metadata", "wrong_key"])
def test_restore_admission_authenticates_sender_metadata_and_ciphertext(tmp_path, damage):
    tmp_path.chmod(0o700)
    key = Ed25519PrivateKey.generate()
    folder, receipt = fixture_backup(tmp_path, key)
    public = key.public_key()
    if damage == "ciphertext":
        (folder / "database.dump.age").write_bytes(b"changed")
    elif damage == "metadata":
        receipt["payload"]["environment"] = "production"
        (folder / "receipt.json").write_text(json.dumps(receipt))
    elif damage == "wrong_key":
        public = Ed25519PrivateKey.generate().public_key()
    if damage:
        with pytest.raises((ValueError, InvalidSignature)):
            backup.verified_receipt(folder, public)
    else:
        assert backup.verified_receipt(folder, public) == receipt["payload"]


def test_retention_keeps_two_verified_backups_and_never_deletes_unknown_data(tmp_path):
    tmp_path.chmod(0o700)
    key = Ed25519PrivateKey.generate()
    keep = [fixture_backup(tmp_path, key, age_days=days)[0] for days in (20, 21)]
    remove = fixture_backup(tmp_path, key, age_days=22)[0]
    foreign = fixture_backup(tmp_path, key, age_days=23, environment="production")[0]
    invalid, _ = fixture_backup(tmp_path, Ed25519PrivateKey.generate(), age_days=24)
    unexpected, _ = fixture_backup(tmp_path, key, age_days=25)
    (unexpected / "operator-note").write_text("retain")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / f"mg-staging-20200101T000000Z-{'a' * 32}"
    link.symlink_to(outside, target_is_directory=True)
    assert (
        backup.prune(
            {"repository": str(tmp_path), "environment": "staging", "retention_days": 14},
            key.public_key(),
        )
        == 1
    )
    assert not remove.exists()
    assert all(p.exists() for p in keep + [foreign, invalid, unexpected, outside])
    assert link.is_symlink()


@pytest.mark.parametrize("kind", ["broad_file", "symlink", "writable_parent"])
def test_sensitive_paths_reject_substitution_and_broad_permissions(tmp_path, kind):
    tmp_path.chmod(0o700)
    file = tmp_path / "secret"
    file.write_text("fixture")
    file.chmod(0o600)
    if kind == "broad_file":
        file.chmod(0o644)
    elif kind == "symlink":
        target = tmp_path / "alias"
        target.symlink_to(file)
        file = target
    else:
        tmp_path.chmod(0o777)
    with pytest.raises(ValueError):
        backup.protected(file)


def test_original_platform_container_cannot_be_used_as_a_restore_target(monkeypatch):
    monkeypatch.setattr(
        backup, "run", lambda *args: b'{"com.docker.compose.service":"platform-db"}'
    )
    with pytest.raises(ValueError, match="separate"):
        backup.inspect_target({"container": "mg-production-platform-db-1"}, restoring=True)
