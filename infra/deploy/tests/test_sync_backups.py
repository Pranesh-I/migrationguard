import hashlib
import importlib.util
import json
import subprocess
from base64 import b64encode
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

spec = importlib.util.spec_from_file_location(
    "sync_backups", Path(__file__).resolve().parents[1] / "sync-backups.py"
)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


def test_saved_ciphertext_is_bound_to_signed_receipt(tmp_path):
    folder = tmp_path / ("mg-staging-20261218T025825Z-" + "a" * 32)
    folder.mkdir()
    archive = folder / "database.dump.age"
    archive.write_bytes(b"encrypted fixture")
    payload = {
        "environment": "staging",
        "backup_id": folder.name,
        "bytes": archive.stat().st_size,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    }
    key = Ed25519PrivateKey.generate()
    receipt = {
        "payload": payload,
        "signature": b64encode(
            key.sign(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
        ).decode(),
    }
    (folder / "receipt.json").write_text(json.dumps(receipt))
    assert sync.verify_saved(folder, key.public_key(), 1024)["sha256"] == payload["sha256"]
    archive.write_bytes(b"encrypted changed")
    with pytest.raises(ValueError, match="hash differs"):
        sync.verify_saved(folder, key.public_key(), 1024)


@pytest.mark.parametrize("scope", ["drive.file", "drive"])
def test_drive_upload_verifies_each_object_and_refuses_overwrite(tmp_path, monkeypatch, scope):
    backup_id = "mg-staging-20261218T025825Z-" + "a" * 32
    backup_folder = tmp_path / backup_id
    backup_folder.mkdir()
    archive = b"age-encryption.org/v1\nencrypted fixture"
    receipt = b"signed fixture"
    (backup_folder / "database.dump.age").write_bytes(archive)
    (backup_folder / "receipt.json").write_bytes(receipt)
    folder = "private_drive_folder"
    config = tmp_path / "rclone.conf"
    config.write_text(f"[recovery]\ntype=drive\nroot_folder_id={folder}\nscope={scope}\n")
    settings = dict(remote="recovery", folder_id=folder, rclone_config=str(config),
                    rclone_executable=str(tmp_path / "rclone"), approved_scope=scope)
    backup = dict(backup_id=backup_id, sha256=hashlib.sha256(archive).hexdigest(),
                  receipt_sha256=hashlib.sha256(receipt).hexdigest())
    entries = []
    delays = []

    def run(command, **_):
        assert command[command.index("--drive-root-folder-id") + 1] == folder
        if "lsjson" in command:
            if not delays:
                raise subprocess.CalledProcessError(
                    1, command, stderr=b"RATE_LIMIT_EXCEEDED"
                )
            return SimpleNamespace(stdout=json.dumps(entries))
        assert command[-4:-2] == ["copyto", "--immutable"]
        name = command[-1].removeprefix("recovery:")
        data = Path(command[-2]).read_bytes()
        entries.append(dict(Name=name, IsDir=False, Size=len(data),
                            Hashes={"sha256": hashlib.sha256(data).hexdigest()}))
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(sync.subprocess, "run", run)
    monkeypatch.setattr(sync.time, "sleep", delays.append)
    result = sync.upload_to_drive(tmp_path, [backup], settings)
    assert delays == [60]
    assert result == {"verified": 2, "uploaded": [
        f"{backup_id}.database.dump.age", f"{backup_id}.receipt.json",
    ]}
    assert sync.upload_to_drive(tmp_path, [backup], settings) == {"verified": 2, "uploaded": []}
    entries[0]["Hashes"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="checksum or size differs"):
        sync.upload_to_drive(tmp_path, [backup], settings)
    assert len(entries) == 2
