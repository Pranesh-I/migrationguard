"""Provision separate local VMware hosts from a checksum-verified Ubuntu OVA.

Requires VMware Workstation/OVF Tool, ssh-keygen and pycdlib. Keys and cloud-init
seeds stay in a private directory outside the checkout. Existing VMs are refused.
"""

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

HOSTS = (
    ("staging-platform", "platform", "staging"),
    ("production-platform", "platform", "production"),
    ("production-runner", "runner", "production"),
)


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--vmware", type=Path,
                        default=Path("C:/Program Files (x86)/VMware/VMware Workstation"))
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--profile", choices=("platforms", "delivery"), default="platforms")
    parser.add_argument("--memory-mib", type=int, default=2048)
    parser.add_argument("--resume", action="store_true", help="Resume this tool's private output")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("This launcher targets VMware Workstation on Windows")
    if args.memory_mib < 1024 or args.memory_mib > 8192 or args.memory_mib % 256:
        parser.error("VM memory must be 1024–8192 MiB in 256 MiB steps")
    hosts = HOSTS if args.profile == "platforms" else (
        ("delivery-executor", "delivery", "management"),
    )
    with args.image.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != args.sha256.lower():
        parser.error("Ubuntu OVA checksum mismatch")
    output = args.output.resolve()
    repo = Path(__file__).resolve().parents[2]
    if output == repo or repo in output.parents:
        parser.error("VMs, keys and seeds must be outside the Git checkout")
    if not args.resume and any((output / name).exists() for name, _, _ in hosts):
        parser.error("A target directory already exists; refusing to replace VM state")
    print(json.dumps({"hosts": hosts, "output": str(output), "ova_sha256": actual}))
    if not args.apply:
        return
    import pycdlib

    output.mkdir(parents=True, exist_ok=True)
    run("icacls", output, "/inheritance:r", "/grant:r", f"{os.getlogin()}:(OI)(CI)F")
    bootstrap_name = "bootstrap-host.sh" if args.profile == "platforms" else "bootstrap-delivery.sh"
    bootstrap = Path(__file__).with_name(bootstrap_name).read_text()
    inventory = []
    for name, role, environment in hosts:
        folder = output / name
        folder.mkdir(exist_ok=args.resume)
        admin = folder / "admin"
        runner = folder / "runner"
        existing = list((folder / "host").rglob("*.vmx"))
        if args.resume and existing:
            if len(existing) != 1 or not admin.is_file():
                raise ValueError("Cannot resume an incomplete or ambiguous host inventory")
            inventory.append({"name": name, "role": role, "environment": environment,
                              "vmx": str(existing[0]), "admin_key": str(admin)})
            continue
        if not admin.exists():
            run("ssh-keygen", "-t", "ed25519", "-N", "", "-f", admin, "-C", f"{name}-admin")
        if role == "runner" and not runner.exists():
            run("ssh-keygen", "-t", "ed25519", "-N", "", "-f", runner, "-C", name)
        config = (
            "#cloud-config\nssh_pwauth: false\ndisable_root: true\nusers:\n"
            "  - name: mg-admin\n    shell: /bin/bash\n    lock_passwd: true\n"
            "    sudo: ['ALL=(ALL) NOPASSWD:ALL']\n    ssh_authorized_keys:\n"
            f"      - {(admin.with_suffix('.pub')).read_text().strip()}\n"
            "write_files:\n  - path: /usr/local/sbin/migrationguard-bootstrap\n"
            "    permissions: '0700'\n    content: |\n"
            + "".join(f"      {line}\n" for line in bootstrap.splitlines())
        )
        if role == "runner":
            config += ("  - path: /etc/migrationguard/runner.pub\n"
                       "    permissions: '0644'\n"
                       f"    content: {runner.with_suffix('.pub').read_text().strip()}\n")
        config += ("runcmd:\n"
                   f"  - [ /usr/local/sbin/migrationguard-bootstrap, {role}, {environment} ]\n")
        user_data, metadata = folder / "user-data", folder / "meta-data"
        user_data.write_text(config, encoding="utf-8", newline="\n")
        metadata.write_text(f"instance-id: mg-079-{name}\nlocal-hostname: mg-{name}\n",
                            encoding="utf-8", newline="\n")
        seed = folder / "seed.iso"
        iso = pycdlib.PyCdlib()
        iso.new(interchange_level=3, joliet=3, rock_ridge="1.09", vol_ident="CIDATA")
        for source, iso_name, name_on_disk in (
            (user_data, "USERDATA", "user-data"), (metadata, "METADATA", "meta-data"),
        ):
            iso.add_file(str(source), iso_path=f"/{iso_name}.;1",
                         joliet_path=f"/{name_on_disk}", rr_name=name_on_disk)
        iso.write(str(seed))
        iso.close()
        vm_files = list((folder / "host").rglob("*.vmx"))
        if not vm_files:
            run(args.vmware / "OVFTool/ovftool.exe", "--diskMode=monolithicSparse",
                f"--name={name}", args.image.resolve(), folder / "host")
            vm_files = list((folder / "host").rglob("*.vmx"))
        if len(vm_files) != 1:
            raise ValueError("Expected exactly one imported VMX under the private host directory")
        vmx = vm_files[0]
        lines = vmx.read_text().splitlines()
        settings = {
            "memsize": str(args.memory_mib), "numvcpus": "2", "ethernet0.present": "TRUE",
            "ethernet0.connectionType": "nat", "ethernet0.startConnected": "TRUE",
            "ethernet0.virtualDev": "vmxnet3", "ethernet0.addressType": "generated",
            "ide1:0.present": "TRUE", "ide1:0.deviceType": "cdrom-image",
            "ide1:0.fileName": str(seed), "ide1:0.startConnected": "TRUE",
            "serial0.present": "TRUE", "serial0.fileType": "file",
            "serial0.fileName": "guest-console.log", "serial0.startConnected": "TRUE",
            "isolation.tools.hgfs.disable": "TRUE", "sharedFolder.maxNum": "0",
            "isolation.tools.copy.disable": "TRUE", "isolation.tools.paste.disable": "TRUE",
            "isolation.tools.dnd.disable": "TRUE", "RemoteDisplay.vnc.enabled": "FALSE",
            "floppy0.present": "FALSE",
        }
        lines = [line for line in lines if line.split("=", 1)[0].strip() not in settings
                 and line.split("=", 1)[0].strip() not in ("ethernet0.address", "ethernet0.vnet")]
        lines += [f'{key} = "{value}"' for key, value in settings.items()]
        vmx.write_text("\n".join(lines) + "\n", encoding="ascii")
        run(args.vmware / "vmrun.exe", "-T", "ws", "start", vmx, "nogui")
        inventory.append({"name": name, "role": role, "environment": environment,
                          "vmx": str(vmx), "admin_key": str(admin)})
        (output / "inventory.private.json").write_text(json.dumps(inventory, indent=2) + "\n")
    (output / "inventory.private.json").write_text(json.dumps(inventory, indent=2) + "\n")


if __name__ == "__main__":
    main()
