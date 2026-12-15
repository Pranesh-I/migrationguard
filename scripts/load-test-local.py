"""Run the operational benchmark on isolated local Docker services."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-image", required=True)
    parser.add_argument("--guest-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    name = f"mg-load-{uuid4().hex[:12]}"
    db, redis = name + "-db", name + "-redis"
    password = uuid4().hex
    docker("network", "create", "--internal", name)
    try:
        docker("run", "-d", "--rm", "--name", db, "--network", name,
               "-e", f"POSTGRES_PASSWORD={password}", "postgres:16-alpine")
        docker("run", "-d", "--rm", "--name", redis, "--network", name, "redis:7-alpine")
        for _ in range(30):
            if subprocess.run(["docker", "exec", db, "pg_isready", "-U", "postgres", "-q"],
                              capture_output=True).returncode == 0:
                break
            sleep(1)
        else:
            raise RuntimeError("Disposable PostgreSQL did not become ready")
        with TemporaryDirectory(prefix="mg-load-") as temporary:
            folder = Path(temporary)
            # Match the host owner of the private results directory on Linux.
            user = ["--user", f"{os.getuid()}:{os.getgid()}"] if os.name == "posix" else []
            measured = subprocess.run([
                "docker", "run", "--rm", *user, "--network", name,
                "--mount", f"type=bind,source={ROOT},target=/workspace,readonly",
                "--mount", f"type=bind,source={folder},target=/results",
                "-w", "/workspace/backend", "-e", "PYTHONPATH=/workspace/backend",
                "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "LOAD_TEST_RESULTS=/results/api.json",
                "-e", f"TEST_DATABASE_ADMIN_URL=postgresql+psycopg://postgres:{password}@{db}/postgres",
                "-e", f"TEST_REDIS_URL=redis://{redis}:6379/0", args.test_image,
                "python", "-m", "pytest", "-c", "pyproject.toml", "-q", "-p", "no:cacheprovider",
                "../scripts/load-test.py", "--junitxml=/results/junit.xml",
            ])
            args.output.parent.mkdir(parents=True, exist_ok=True)
            for source, destination in (
                (folder / "api.json", args.output.with_suffix(".partial.json")),
                (folder / "junit.xml", args.output.with_suffix(".xml")),
            ):
                if source.exists():
                    destination.write_bytes(source.read_bytes())
            measured.check_returncode()
            environment = os.environ.copy()
            environment["PYTHONPATH"] = os.pathsep.join(
                [str(ROOT / "backend"), str(ROOT), environment.get("PYTHONPATH", "")]
            )
            subprocess.run([
                sys.executable, str(ROOT / "scripts/load-test-runner.py"),
                "--image", args.guest_image, "--output", str(folder / "runner.json"),
            ], env=environment, check=True)
            result = json.loads((folder / "api.json").read_text())
            result.update(json.loads((folder / "runner.json").read_text()))
            info = json.loads(docker("info", "--format", "{{json .}}"))
            result["environment"].update({
                "docker_server": info["ServerVersion"], "docker_os": info["OperatingSystem"],
                "cpus": info["NCPU"], "memory_bytes": info["MemTotal"],
                "test_image_id": json.loads(docker("image", "inspect", args.test_image))[0]["Id"],
                "postgres": docker("exec", db, "postgres", "--version"),
                "redis_server": docker("exec", redis, "redis-server", "--version"),
            })
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n")
            args.output.with_suffix(".xml").write_bytes((folder / "junit.xml").read_bytes())
            print(f"Verified benchmark saved to {args.output.resolve()}")
    finally:
        for container in (redis, db):
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        subprocess.run(["docker", "network", "rm", name], capture_output=True)


if __name__ == "__main__":
    main()
