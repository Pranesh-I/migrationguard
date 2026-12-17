"""Install a root-owned, no-argument delivery gateway and receipt signing key."""

import base64
import json
import os
import stat
import subprocess
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main():
    if os.geteuid() != 0:
        raise SystemExit("Run as the host administrator")
    root = Path(__file__).resolve().parents[2]
    if root != Path("/opt/migrationguard"):
        raise SystemExit("Install only from the root-owned deployed checkout")
    # Archives prepared on Windows may carry group/world-write bits. Every
    # imported module and interpreter dependency must be protected before sudo
    # exposes the gateway; protecting only its wrapper leaves a root escalation.
    for path in (root, *root.rglob("*")):
        os.chown(path, 0, 0, follow_symlinks=False)
        if not path.is_symlink():
            path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o022)
    key_path = Path("/etc/migrationguard/secrets/delivery-receipt.pem")
    if not key_path.exists():
        key = Ed25519PrivateKey.generate()
        descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
    key = serialization.load_pem_private_key(key_path.read_bytes(), None)
    policy = Path("/etc/migrationguard/delivery-policy.json")
    config = json.loads(policy.read_text()) if policy.exists() else {}
    config["receipt_key"] = str(key_path)
    policy.write_text(json.dumps(config))
    policy.chmod(0o600)
    gateway = Path("/usr/local/sbin/migrationguard-deliver")
    gateway.write_text(
        "#!/bin/sh\nexec /opt/migrationguard/.venv/bin/python -I "
        "/opt/migrationguard/infra/deploy/apply-delivery.py\n"
    )
    gateway.chmod(0o755)
    sudoers = Path("/etc/sudoers.d/migrationguard-delivery")
    sudoers.write_text('mg-deploy ALL=(root) NOPASSWD: /usr/local/sbin/migrationguard-deliver ""\n')
    sudoers.chmod(0o440)
    subprocess.run(["visudo", "-cf", str(sudoers)], check=True, capture_output=True)
    print(
        json.dumps(
            {
                "receipt_public_key": base64.b64encode(
                    key.public_key().public_bytes(
                        serialization.Encoding.Raw,
                        serialization.PublicFormat.Raw,
                    )
                ).decode()
            }
        )
    )


if __name__ == "__main__":
    main()
