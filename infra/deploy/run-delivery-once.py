"""Configure a label-isolated ephemeral runner for exactly one delivery job."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path


def main():
    os.umask(0o077)
    if os.geteuid() == 0:
        raise ValueError("Runner must be unprivileged")
    raw = sys.stdin.buffer.read(16385)
    if len(raw) > 16384:
        raise ValueError("Oversized runner configuration")
    config = json.loads(raw)
    if (
        set(config) != {"label", "name", "registration_token"}
        or not re.fullmatch(r"migrationguard-delivery-[0-9]+-[0-9]+-[a-f0-9]{24}", config["label"])
        or not re.fullmatch(r"mg-delivery-[0-9]+-[0-9]+", config["name"])
    ):
        raise ValueError("Unexpected delivery runner identity")
    folder = Path.home() / "runner"
    subprocess.run(
        [
            str(folder / "config.sh"),
            "--unattended",
            "--ephemeral",
            "--disableupdate",
            "--no-default-labels",
            "--labels",
            config["label"],
            "--name",
            config["name"],
            "--url",
            "https://github.com/Pranesh-I/migrationguard",
            "--token",
            config["registration_token"],
        ],
        cwd=folder,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=120,
    )
    result = subprocess.run(
        [str(folder / "run.sh")],
        cwd=folder,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=1800,
        check=False,
    )
    print(json.dumps({"runner_exit": result.returncode}))
    return result.returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("Ephemeral delivery executor failed") from None
