"""Run the task 083 recovery drill using labelled, disposable local Docker fixtures."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from secrets import token_hex
from time import sleep
from uuid import uuid4

POSTGRES = "postgres@sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585"
REDIS = "redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    base = args.workspace.resolve()
    if os.name != "posix" or base == root or root in base.parents:
        parser.error("Use a private Linux workspace outside the checkout")
    os.umask(0o077)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if base.is_symlink() or base.stat().st_uid != os.geteuid() or base.stat().st_mode & 0o077:
        parser.error("Verification workspace must be owner-private")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GITHUB_") and key not in {"GH_TOKEN", "RUNNER_TOKEN"}
    }
    prefix = "mg083-" + uuid4().hex[:12]
    owned = []

    def docker(*command):
        return (
            subprocess.check_output(
                ["docker", *command], env=env, stderr=subprocess.DEVNULL, timeout=180
            )
            .decode()
            .strip()
        )

    def port(container, key):
        return json.loads(
            docker("inspect", "--format", "{{json .NetworkSettings.Ports}}", container)
        )[key][0]["HostPort"]

    private_env = base / (prefix + ".env")
    try:
        for image in (POSTGRES, REDIS):
            try:
                docker("image", "inspect", image)
            except subprocess.CalledProcessError:
                docker("pull", image)
        password = token_hex(24)
        private_env.write_text("POSTGRES_PASSWORD=" + password + "\n")
        private_env.chmod(0o600)
        for role in ("source", "target"):
            name = prefix + "-" + role
            command = [
                "run",
                "-d",
                "--name",
                name,
                "--env-file",
                str(private_env),
                "-p",
                "127.0.0.1::5432",
                "--tmpfs",
                "/var/lib/postgresql/data:rw,size=256m",
                "--label",
                "com.docker.compose.service=platform-db",
                "--label",
                "com.migrationguard.backup-verification=task083",
            ]
            if role == "target":
                command += ["--label", "com.migrationguard.restore-target=true"]
            docker(*command, POSTGRES)
            owned.append(name)
        redis = prefix + "-redis"
        docker(
            "run",
            "-d",
            "--name",
            redis,
            "-p",
            "127.0.0.1::6379",
            "--label",
            "com.migrationguard.backup-verification=task083",
            REDIS,
            "redis-server",
            "--save",
            "",
            "--appendonly",
            "no",
        )
        owned.append(redis)
        for name in owned[:2]:
            for _ in range(45):
                try:
                    docker("exec", name, "pg_isready", "-U", "postgres")
                    break
                except subprocess.CalledProcessError:
                    sleep(1)
            else:
                raise RuntimeError("Disposable PostgreSQL did not become ready")
        env.update(
            TEST_DATABASE_ADMIN_URL="postgresql+psycopg://postgres:"
            + password
            + "@127.0.0.1:"
            + port(owned[0], "5432/tcp")
            + "/postgres",
            MG_BACKUP_TARGET_ADMIN_URL="postgresql+psycopg://postgres:"
            + password
            + "@127.0.0.1:"
            + port(owned[1], "5432/tcp")
            + "/postgres",
            TEST_REDIS_URL="redis://127.0.0.1:" + port(redis, "6379/tcp") + "/0",
            MG_BACKUP_INTEGRATION="1",
            MG_BACKUP_SOURCE_CONTAINER=owned[0],
            MG_BACKUP_TARGET_CONTAINER=owned[1],
            MG_BACKUP_EVIDENCE=str(base / "recovery-evidence.json"),
            MG_BACKUP_ARTIFACTS=str(base / "artifacts"),
        )
        with (base / "recovery-test.log").open("wb") as log:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-c",
                    "backend/pyproject.toml",
                    "backend/tests/integration/test_backup_recovery.py",
                ],
                cwd=root,
                env=env,
                stdout=log,
                stderr=log,
                timeout=300,
                check=False,
            )
        if result.returncode:
            raise RuntimeError("Recovery drill failed; inspect its private test log")
        results = {
            name: json.loads((base / (name + "-recovery-evidence.json")).read_text())
            for name in ("staging", "production")
        }
        (base / "verification.json").write_text(json.dumps(results, indent=2) + "\n")
        print(json.dumps({"status": "verified", "environments": results}))
    finally:
        for name in owned:
            try:
                labels = json.loads(docker("inspect", "--format", "{{json .Config.Labels}}", name))
                if labels.get("com.migrationguard.backup-verification") == "task083":
                    docker("rm", "-f", "-v", name)
            except subprocess.SubprocessError:
                pass
        private_env.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
