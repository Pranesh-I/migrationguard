"""Launch a fresh PostgreSQL rehearsal guest with the postgres16-v1 caps."""

import argparse
import re
import subprocess

IMAGE_REFERENCE = re.compile(r"(?:[a-z0-9][a-z0-9./:_-]*@)?sha256:[0-9a-f]{64}")
DATA_TMPFS = "/var/lib/postgresql/data:rw,noexec,nosuid,nodev,size=256m,uid=70,gid=70,mode=0700"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="local image ID or pre-pulled repository reference by digest")
    args = parser.parse_args()
    if not IMAGE_REFERENCE.fullmatch(args.image):
        parser.error("use an immutable sha256 image reference")

    subprocess.run(
        [
            "docker", "run", "--detach", "--rm", "--pull=never", "--network=none",
            "--ipc=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges=true", "--memory=512m", "--memory-swap=512m",
            "--cpus=1", "--pids-limit=128", "--tmpfs", DATA_TMPFS, args.image,
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
