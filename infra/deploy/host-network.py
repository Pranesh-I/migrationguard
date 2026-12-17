"""Configure a dedicated local VM address outside the hypervisor's DHCP pool."""

import argparse
import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", required=True, help="IPv4 address/prefix")
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--dns", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    address = ipaddress.IPv4Interface(args.address)
    gateway, dns = map(ipaddress.IPv4Address, (args.gateway, args.dns))
    if not address.ip.is_private or gateway not in address.network:
        parser.error("Expected a private VM address and a gateway in its subnet")
    routes = json.loads(subprocess.check_output(["ip", "-j", "route", "show", "default"]))
    interface = routes[0]["dev"]
    if not re.fullmatch(r"[a-zA-Z0-9_.:-]+", interface):
        parser.error("Unexpected network interface name")
    config = {"network": {"version": 2, "ethernets": {interface: {
        "dhcp4": False, "dhcp6": False, "addresses": [str(address)],
        "routes": [{"to": "default", "via": str(gateway)}],
        "nameservers": {"addresses": [str(dns)]},
    }}}}
    print(json.dumps(config, indent=2))
    if not args.apply:
        return
    if os.geteuid() != 0:
        parser.error("Apply requires the VM administrator")
    path = Path("/etc/netplan/60-migrationguard.yaml")
    path.write_text(json.dumps(config) + "\n")
    path.chmod(0o600)
    Path("/etc/cloud/cloud.cfg.d/99-migrationguard-network.cfg").write_text(
        "network: {config: disabled}\n",
    )
    subprocess.run(["netplan", "generate"], check=True)
    subprocess.run(["systemd-run", "--unit", f"mg-network-{uuid4().hex[:8]}",
                    "--on-active=2s", "/usr/sbin/netplan", "apply"], check=True)


if __name__ == "__main__":
    main()
