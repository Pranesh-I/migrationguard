"""Prepare a root-owned daily backup timer. Enable only after environment clearance."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from backup import protected
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def unit_files(python, root, config):
    return {
        "migrationguard-backup.service": f"""[Unit]
Description=MigrationGuard signed encrypted PostgreSQL backup
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart={python} -I {root}/infra/deploy/backup.py backup --config {config}
UMask=0077
RuntimeDirectory=migrationguard-backup
RuntimeDirectoryMode=0700
RuntimeDirectoryPreserve=yes
Environment=DOCKER_CONFIG=/run/migrationguard-backup/docker
TimeoutStartSec=20min
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=/var/backups/migrationguard /run/migrationguard-backup
""",
        "migrationguard-backup.timer": """[Unit]
Description=Twice-daily MigrationGuard encrypted database backup

[Timer]
OnCalendar=*-*-* 02,14:00:00 UTC
RandomizedDelaySec=15min
Persistent=true
Unit=migrationguard-backup.service

[Install]
WantedBy=timers.target
""",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipient", required=True, help="Offline-held age public recipient")
    parser.add_argument("--retention-days", type=int, default=14)
    parser.add_argument("--enable", action="store_true", help="Activate the reviewed daily timer")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run as the cleared platform administrator")
    if not 1 <= args.retention_days <= 3650:
        parser.error("Retention must be between 1 and 3650 days")
    if not re.fullmatch(r"age1[0-9a-z]{58}", args.recipient):
        parser.error("Use a native age public recipient, never a private identity")
    root = Path(__file__).resolve().parents[2]
    if root != Path("/opt/migrationguard") or not shutil.which("age"):
        parser.error("Requires the protected host checkout and the age package")
    for path in (root, *root.rglob("*")):
        if not path.is_symlink():
            protected(path, secret=False, directory=path.is_dir())
    environment = Path("/etc/migrationguard/environment").read_text().strip()
    if environment not in {"staging", "production"}:
        parser.error("Expected staging or production platform")
    os.umask(0o077)
    secret = Path("/etc/migrationguard/secrets/backup-signing.pem")
    if not secret.exists():
        key = Ed25519PrivateKey.generate()
        with secret.open("xb") as stream:
            stream.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
    key = serialization.load_pem_private_key(protected(secret).read_bytes(), None)
    public = Path("/etc/migrationguard/backup-signing.pub")
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    public.chmod(0o644)
    repository = Path("/var/backups/migrationguard")
    repository.mkdir(mode=0o700, exist_ok=True)
    protected(repository, directory=True)
    runtime = Path("/run/migrationguard-backup")
    runtime.mkdir(mode=0o700, exist_ok=True)
    protected(runtime, directory=True)
    config = Path("/etc/migrationguard/backup.json")
    value = {
        "version": 1,
        "environment": environment,
        "container": f"mg-{environment}-platform-db-1",
        "database": "migrationguard",
        "user": "migrationguard_admin",
        "runtime_dir": "/run/migrationguard-backup",
        "timeout": 900,
        "repository": str(repository),
        "recipient": args.recipient,
        "signing_key": str(secret),
        "retention_days": args.retention_days,
    }
    config.write_text(json.dumps(value, indent=2) + "\n")
    config.chmod(0o600)
    for name, content in unit_files(sys.executable, root, config).items():
        path = Path("/etc/systemd/system") / name
        path.write_text(content)
        path.chmod(0o644)
    subprocess.run(
        [
            "systemd-analyze",
            "verify",
            "/etc/systemd/system/migrationguard-backup.service",
            "/etc/systemd/system/migrationguard-backup.timer",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    if args.enable:
        subprocess.run(["systemctl", "enable", "--now", "migrationguard-backup.timer"], check=True)
    print(
        json.dumps(
            {
                "environment": environment,
                "timer_enabled": args.enable,
                "trusted_public_key": str(public),
                "retention_days": args.retention_days,
            }
        )
    )


if __name__ == "__main__":
    main()
