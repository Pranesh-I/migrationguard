import hashlib
import importlib.util
import json
from base64 import b64encode
from pathlib import Path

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
