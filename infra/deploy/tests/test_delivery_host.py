import base64
import importlib.util
import json
from copy import deepcopy
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

pytest.importorskip("fcntl", reason="Host delivery is Linux-only")
spec = importlib.util.spec_from_file_location(
    "host_delivery",
    Path(__file__).resolve().parents[1] / "apply-delivery.py",
)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
MANIFEST = {
    "tag": "v0.1.0-rc.1",
    "commit": "a" * 40,
    "migration_head": "0016_github_check_outbox",
    "images": {
        role: "ghcr.io/pranesh-i/migrationguard/" + role + "@sha256:" + "b" * 64
        for role in ("backend", "web")
    },
}


@pytest.mark.parametrize("damage", [None, "manifest", "signature", "environment", "smoke"])
def test_production_promotes_only_the_exact_signed_staging_result(damage):
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(
        key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
    ).decode()
    payload = {
        "schema_version": 1,
        "environment": "staging",
        "manifest_sha256": "c" * 64,
        "images": MANIFEST["images"],
        "commit": MANIFEST["commit"],
        "migration_revision": MANIFEST["migration_head"],
        "smoke": "passed",
    }
    if damage in {"environment", "smoke"}:
        payload[damage] = "invalid"
    receipt = {
        "payload": payload,
        "signature": base64.b64encode(key.sign(host.canonical(payload))).decode(),
    }
    if damage == "signature":
        receipt["signature"] = base64.b64encode(b"0" * 64).decode()
    candidate = deepcopy(MANIFEST)
    if damage == "manifest":
        candidate["images"]["backend"] = candidate["images"]["backend"].replace("b" * 64, "d" * 64)
    if damage:
        with pytest.raises((ValueError, InvalidSignature)):
            host.verify_staging(receipt, public, candidate, "c" * 64)
    else:
        host.verify_staging(receipt, public, candidate, "c" * 64)


def test_migration_failure_never_replaces_services(tmp_path, monkeypatch):
    calls = []

    def execute(args, **kwargs):
        calls.append(args)
        if args[:3] == ["docker", "image", "inspect"]:
            return json.dumps(
                [
                    {
                        "Architecture": "amd64",
                        "Os": "linux",
                        "Config": {
                            "Labels": {
                                "org.opencontainers.image.revision": MANIFEST["commit"],
                                "org.opencontainers.image.version": MANIFEST["tag"],
                                "org.opencontainers.image.source": "https://github.com/Pranesh-I/migrationguard",
                            }
                        },
                    }
                ]
            ).encode()
        if "run" in args:
            raise RuntimeError("Migration fixture failed")
        return b""

    monkeypatch.setattr(host, "execute", execute)
    with pytest.raises(RuntimeError):
        host.apply_verified(MANIFEST, "c" * 64, "staging", 1, state=tmp_path)
    assert any("run" in args and "migrate" in args for args in calls)
    assert not any("up" in args for args in calls)


def test_staging_delivery_includes_digest_pinned_reconciler():
    staging = host.compose("staging", Path("release.env"))
    production = host.compose("production", Path("release.env"))
    assert "github-reconciler" in host.platform_services(staging)
    assert "github-reconciler" not in host.platform_services(production)
    assert str(host.ROOT / "compose.github.yaml") in staging
