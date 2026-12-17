"""Prepare operational alert/retention timers; activation requires environment clearance."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from backup import protected


def unit_files(python, root, environment):
    return {
        "migrationguard-operations.service": f"""[Unit]
Description=MigrationGuard private operational alert inbox
After=docker.service

[Service]
Type=oneshot
ExecStart={python} -I {root}/infra/deploy/operations.py --environment {environment}
TimeoutStartSec=3min
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/migrationguard/operations
""",
        "migrationguard-operations.timer": """[Unit]
Description=Evaluate MigrationGuard operational alerts every minute

[Timer]
OnBootSec=3min
OnUnitActiveSec=1min
AccuracySec=5s
Unit=migrationguard-operations.service

[Install]
WantedBy=timers.target
""",
        "migrationguard-retention.service": f"""[Unit]
Description=MigrationGuard bounded owner-only content retention
After=docker.service

[Service]
Type=oneshot
ExecStart=/bin/bash {root}/infra/deploy/compose-host.sh {environment} \\
  run --rm -T --no-deps migrate python -m app.jobs.retention --apply --batch 100
TimeoutStartSec=5min
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
""",
        "migrationguard-retention.timer": """[Unit]
Description=Daily MigrationGuard evidence/input/report/audit retention

[Timer]
OnCalendar=*-*-* 03:00:00 UTC
RandomizedDelaySec=10min
Persistent=true
Unit=migrationguard-retention.service

[Install]
WantedBy=timers.target
""",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    if os.geteuid() != 0 or root != Path("/opt/migrationguard"):
        parser.error("Use the cleared administrator and protected host checkout")
    for path in (root, *root.rglob("*")):
        if not path.is_symlink():
            protected(path, secret=False, directory=path.is_dir())
    environment = Path("/etc/migrationguard/environment").read_text().strip()
    if environment not in {"staging", "production"}:
        parser.error("Invalid environment marker")
    directory = Path("/var/lib/migrationguard/operations")
    directory.mkdir(mode=0o700, exist_ok=True)
    protected(directory, directory=True)
    files = []
    for name, content in unit_files(sys.executable, root, environment).items():
        path = Path("/etc/systemd/system") / name
        path.write_text(content)
        path.chmod(0o644)
        files.append(str(path))
    subprocess.run(["systemd-analyze", "verify", *files], check=True, capture_output=True)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    if args.enable:
        subprocess.run(
            [
                "systemctl",
                "enable",
                "--now",
                "migrationguard-retention.timer",
                "migrationguard-operations.timer",
            ],
            check=True,
        )
    print("Operations units prepared; timers " + ("enabled" if args.enable else "not enabled"))


if __name__ == "__main__":
    main()
