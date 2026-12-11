"""Launch a fresh PostgreSQL rehearsal guest with the postgres16-v1 caps."""

import argparse
import re
import subprocess

IMAGE_REFERENCE = re.compile(r"(?:[a-z0-9][a-z0-9./:_-]*@)?sha256:[0-9a-f]{64}")
DATA_TMPFS = "/var/lib/postgresql/data:rw,noexec,nosuid,nodev,size=256m,uid=70,gid=70,mode=0700"


def docker_run_args(
    image: str, *, name: str | None = None, labels: tuple[str, ...] = (),
) -> list[str]:
    if not IMAGE_REFERENCE.fullmatch(image):
        raise ValueError("use an immutable sha256 image reference")
    args = [
        "docker", "run", "--detach", "--rm", "--pull=never", "--network=none",
        "--ipc=none", "--cgroupns=private", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges=true", "--memory=512m", "--memory-swap=512m",
        "--cpus=1", "--pids-limit=128", "--tmpfs", DATA_TMPFS,
    ]
    if name is not None:
        args.extend(("--name", name))
    for label in labels:
        args.extend(("--label", label))
    return [*args, image]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="local image ID or pre-pulled repository reference by digest")
    args = parser.parse_args()
    try:
        command = docker_run_args(args.image)
    except ValueError as error:
        parser.error(str(error))
    subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
