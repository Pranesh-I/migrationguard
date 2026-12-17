"""Copy an encrypted backup off-host over pinned SSH; verify its trusted signature."""

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from threading import Timer

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def ssh(args, filename):
    remote = str(PurePosixPath(args.repository) / args.backup_id / filename)
    return subprocess.Popen(
        [
            "ssh",
            "-F",
            "NUL" if os.name == "nt" else "/dev/null",
            "-i",
            str(args.identity),
            "-o",
            "UserKnownHostsFile=" + str(args.known_hosts),
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ServerAliveInterval=15",
            args.user + "@" + args.host,
            "sudo -n /bin/cat -- " + shlex.quote(remote),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


def copy(args):
    if (
        not re.fullmatch(r"mg-(staging|production)-\d{8}T\d{6}Z-[a-f0-9]{32}", args.backup_id)
        or not PurePosixPath(args.repository).is_absolute()
        or ".." in PurePosixPath(args.repository).parts
        or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,62}", args.user)
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.:-]{0,252}", args.host)
    ):
        raise ValueError("Invalid pinned backup source")
    public = serialization.load_pem_public_key(args.trusted_key.read_bytes())
    if not isinstance(public, Ed25519PublicKey):
        raise ValueError("Expected an independently pinned Ed25519 public key")
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.output.is_symlink() or (args.output / args.backup_id).exists():
        raise ValueError("Refusing to replace backup evidence")
    if os.name == "nt":
        if args.output.is_junction():
            raise ValueError("Expected a private directory, not a junction")
        script = r"""$ErrorActionPreference='Stop'
$allowed=@([Security.Principal.WindowsIdentity]::GetCurrent().User.Value,
           'S-1-5-18','S-1-5-32-544')
$directory=[IO.DirectoryInfo]::new($env:MG_BACKUP_OUTPUT)
$acl=$directory.GetAccessControl()
foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
 if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $allowed) {
  exit 1
 }
}
exit 0
"""
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            env=dict(os.environ, MG_BACKUP_OUTPUT=str(args.output)),
            capture_output=True,
            timeout=30,
        )
        if result.returncode:
            raise ValueError("Restrict off-host output ACLs to the operator before copying")
    elif args.output.stat().st_uid != os.geteuid() or args.output.stat().st_mode & 0o077:
        raise ValueError("Off-host output requires an owner-private directory")
    with tempfile.TemporaryDirectory(prefix=".incoming-", dir=args.output) as temporary:
        folder = Path(temporary)
        process = ssh(args, "receipt.json")
        timer = Timer(60, process.kill)
        timer.daemon = True
        timer.start()
        try:
            raw = process.stdout.read(65537)
            process.stdout.close()
            if process.wait(timeout=10) or len(raw) > 65536:
                raise ValueError("Could not read a bounded backup receipt")
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
        receipt = json.loads(raw)
        public.verify(
            base64.b64decode(receipt["signature"], validate=True),
            json.dumps(receipt["payload"], sort_keys=True, separators=(",", ":")).encode(),
        )
        payload = receipt["payload"]
        if (
            payload["backup_id"] != args.backup_id
            or not args.backup_id.startswith("mg-" + payload["environment"] + "-")
            or type(payload["bytes"]) is not int
            or not 0 < payload["bytes"] <= args.max_bytes
            or not re.fullmatch(r"[a-f0-9]{64}", payload["sha256"])
        ):
            raise ValueError("Backup receipt identity differs")
        with (folder / "receipt.json").open("xb") as receipt_file:
            receipt_file.write(raw)
            receipt_file.flush()
            os.fsync(receipt_file.fileno())
        process = ssh(args, "database.dump.age")
        timer = Timer(900, process.kill)
        timer.daemon = True
        timer.start()
        size = 0
        digest = hashlib.sha256()
        try:
            with (folder / "database.dump.age").open("xb") as output:
                while block := process.stdout.read(65536):
                    size += len(block)
                    if size > payload["bytes"]:
                        raise ValueError("Backup transfer exceeds the signed size")
                    digest.update(block)
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
            process.stdout.close()
            if process.wait(timeout=10) or size != payload["bytes"]:
                raise ValueError("Backup transfer incomplete")
            if digest.hexdigest() != payload["sha256"]:
                raise ValueError("Off-host ciphertext hash differs")
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
        for file in folder.iterdir():
            file.chmod(0o600)
        folder.rename(args.output / args.backup_id)
    return {"status": "copied_and_verified", "backup_id": args.backup_id, "bytes": size}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("host", "user", "repository", "backup-id"):
        parser.add_argument("--" + field, required=True)
    for field in ("identity", "known-hosts", "trusted-key", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--max-bytes", type=int, default=10 * 1024**3)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(json.dumps(copy(args)))
    except Exception:
        parser.exit(1, "Off-host backup copy denied or failed; no credentials are logged\n")


if __name__ == "__main__":
    main()
