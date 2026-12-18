"""Pull all available signed platform backups into the operator's private store."""

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

SPEC = importlib.util.spec_from_file_location(
    "pull_backup", Path(__file__).with_name("pull-backup.py")
)
pull_backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pull_backup)
BACKUP_ID = re.compile(r"mg-(staging|production)-\d{8}T\d{6}Z-[a-f0-9]{32}")


def verify_saved(folder, public, max_bytes):
    if (
        not BACKUP_ID.fullmatch(folder.name)
        or folder.is_symlink()
        or (os.name == "nt" and folder.is_junction())
        or {path.name for path in folder.iterdir()} != {"receipt.json", "database.dump.age"}
    ):
        raise ValueError("Unexpected recovery folder")
    receipt_file, archive = folder / "receipt.json", folder / "database.dump.age"
    if any(path.is_symlink() or not path.is_file() for path in (receipt_file, archive)):
        raise ValueError("Unexpected recovery file")
    with receipt_file.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Oversized signed backup receipt")
    receipt = json.loads(raw)
    payload = receipt["payload"]
    public.verify(
        base64.b64decode(receipt["signature"], validate=True),
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(),
    )
    if (
        payload["backup_id"] != folder.name
        or not folder.name.startswith("mg-" + payload["environment"] + "-")
        or type(payload["bytes"]) is not int
        or not 0 < payload["bytes"] <= max_bytes
        or archive.stat().st_size != payload["bytes"]
    ):
        raise ValueError("Saved backup identity or size differs")
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != payload["sha256"]:
        raise ValueError("Saved ciphertext hash differs")
    return {
        "backup_id": folder.name,
        "bytes": payload["bytes"],
        "sha256": digest,
        "receipt_sha256": hashlib.sha256(raw).hexdigest(),
    }


def catalog(host):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.:-]{0,252}", host["host"]):
        raise ValueError("Invalid pinned host")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,62}", host["user"]):
        raise ValueError("Invalid pinned user")
    result = subprocess.run(
        [
            "ssh", "-F", "NUL" if os.name == "nt" else "/dev/null",
            "-i", host["identity"], "-o", "UserKnownHostsFile=" + host["known_hosts"],
            "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=10",
            host["user"] + "@" + host["host"],
            "sudo -n /opt/migrationguard/.venv/bin/python -I "
            "/opt/migrationguard/infra/deploy/backup.py catalog "
            "--config /etc/migrationguard/backup.json",
        ],
        capture_output=True, check=True, timeout=90,
    )
    return json.loads(result.stdout)["backups"]


def sync(config):
    output = Path(config["output"])
    max_bytes = config.get("max_bytes", 10 * 1024**3)
    if not output.is_dir() or output.is_symlink() or (os.name == "nt" and output.is_junction()):
        raise ValueError("Use the provisioned private operator store")
    if not 0 < max_bytes <= 10 * 1024**3:
        raise ValueError("Invalid transfer size cap")
    if sorted(host["environment"] for host in config["hosts"]) != ["production", "staging"]:
        raise ValueError("Configure exactly the two separate platforms")
    results = []
    for host in config["hosts"]:
        environment = host["environment"]
        public = serialization.load_pem_public_key(Path(host["trusted_key"]).read_bytes())
        if not isinstance(public, Ed25519PublicKey):
            raise ValueError("Expected a pinned Ed25519 signing key")
        available = catalog(host)
        if not available:
            raise ValueError("No completed backups on platform")
        for item in available:
            identifier = item["backup_id"]
            if (
                not BACKUP_ID.fullmatch(identifier)
                or not identifier.startswith(f"mg-{environment}-")
            ):
                raise ValueError("Catalog identity differs from its host")
            folder = output / identifier
            if not folder.exists():
                args = argparse.Namespace(
                    host=host["host"], user=host["user"], repository="/var/backups/migrationguard",
                    identity=Path(host["identity"]), known_hosts=Path(host["known_hosts"]),
                    trusted_key=Path(host["trusted_key"]), backup_id=identifier,
                    output=output, max_bytes=max_bytes,
                )
                pull_backup.copy(args)
        # Retained local copies can predate the platform's own retention window.
        for folder in sorted(output.glob(f"mg-{environment}-*")):
            results.append(verify_saved(folder, public, max_bytes))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps({"backups": sync(json.loads(args.config.read_text()))}))
    except Exception:
        parser.exit(1, "Scheduled backup sync failed; no credentials or backup bytes logged\n")


if __name__ == "__main__":
    main()
