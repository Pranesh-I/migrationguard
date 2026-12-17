"""Install a management-only deploy identity without administrator privileges."""

import argparse
import ipaddress
import os
import pwd
import re
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--management-address", required=True)
    parser.add_argument("--delivery-address")
    args = parser.parse_args()
    if os.name != "posix" or os.geteuid() != 0:
        parser.error("Run as the platform VM administrator")
    address = ipaddress.IPv4Address(args.management_address)
    sources = str(address)
    if args.delivery_address:
        sources += "," + str(ipaddress.IPv4Address(args.delivery_address))
    key = args.public_key.read_text().strip()
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}(?: [a-zA-Z0-9@._-]+)?", key):
        parser.error("Expected one plain Ed25519 public key")
    try:
        account = pwd.getpwnam("mg-deploy")
    except KeyError:
        subprocess.run(["useradd", "--create-home", "--shell", "/bin/bash", "mg-deploy"],
                       check=True)
        account = pwd.getpwnam("mg-deploy")
    # Do not silently retain operator or Docker privileges on an existing account.
    groups = subprocess.check_output(["id", "-nG", "mg-deploy"], text=True).split()
    if set(groups) != {"mg-deploy"} or account.pw_uid == 0:
        parser.error("Deploy account has unexpected privileges; inspect before proceeding")
    ssh = Path(account.pw_dir) / ".ssh"
    ssh.mkdir(mode=0o700, exist_ok=True)
    os.chown(ssh, account.pw_uid, account.pw_gid)
    ssh.chmod(0o700)
    authorized = ssh / "authorized_keys"
    authorized.write_text(f'from="{sources}",restrict {key}\n')
    os.chown(authorized, account.pw_uid, account.pw_gid)
    authorized.chmod(0o600)
    incoming = Path("/var/lib/migrationguard/incoming")
    incoming.mkdir(parents=True, exist_ok=True)
    os.chown(incoming, account.pw_uid, account.pw_gid)
    incoming.chmod(0o700)
    Path("/etc/ssh/sshd_config.d/70-migrationguard-deploy.conf").write_text(
        "Match User mg-deploy\n    PasswordAuthentication no\n    KbdInteractiveAuthentication no\n"
        "    AllowTcpForwarding no\n    AllowAgentForwarding no\n    PermitTTY no\n"
        "    X11Forwarding no\nMatch all\n",
    )
    subprocess.run(["sshd", "-t"], check=True)
    subprocess.run(["systemctl", "reload", "ssh.service"], check=True)
    print("Management-only deploy SSH configured; no sudo or Docker membership")


if __name__ == "__main__":
    main()
