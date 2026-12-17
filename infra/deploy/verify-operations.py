"""Task 085 isolated PostgreSQL/Redis, retention timer, cleanup and alert drills."""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from secrets import token_hex
from time import sleep, time
from uuid import uuid4

POSTGRES = "postgres@sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585"
REDIS = "redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    if os.geteuid() == 0 or not os.environ.get("DOCKER_HOST", "").startswith("unix:///run/user/"):
        parser.error("Use the isolated rootless runner")
    os.umask(0o077)
    base = args.workspace.resolve()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root == base or root in base.parents or base.stat().st_mode & 0o077:
        parser.error("Use an owner-private workspace outside the checkout")
    prefix = "mg085-" + uuid4().hex[:12]
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"GH_TOKEN", "RUNNER_TOKEN"} and not key.startswith("GITHUB_")
    }
    env["PYTHONPATH"] = str(root / "backend")
    containers, units = [], []
    private = base / "private.env"

    def run(command, *, allow=False):
        result = subprocess.run(command, env=env, capture_output=True, timeout=600, check=False)
        if result.returncode and not allow:
            (base / "failure.stderr").write_bytes(result.stderr)
            raise RuntimeError("Isolated drill failed; inspect private diagnostics")
        return result

    def docker(*command):
        return run(["docker", *command]).stdout.decode().strip()

    def start(name, image, *extra):
        docker(
            "run",
            "-d",
            "--name",
            name,
            "--label",
            "com.migrationguard.operations-fixture=" + prefix,
            *extra,
            image,
        )
        containers.append(name)

    def port(name, key):
        return json.loads(docker("inspect", name))[0]["NetworkSettings"]["Ports"][key][0][
            "HostPort"
        ]

    def timer(label, command, *, seconds="1s", environment_file=None):
        name = prefix + "-" + label
        folder = Path.home() / ".config/systemd/user"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        unit = folder / (name + ".service")
        timer_file = folder / (name + ".timer")
        unit.write_text(
            "[Unit]\nDescription=Disposable task 085 drill\n[Service]\nType=oneshot\n"
            + "WorkingDirectory="
            + str(root / "backend")
            + "\n"
            + ("EnvironmentFile=" + str(environment_file) + "\n" if environment_file else "")
            + "Environment=PYTHONPATH="
            + str(root / "backend")
            + ":"
            + str(root)
            + "\n"
            + "Environment=DOCKER_HOST="
            + env["DOCKER_HOST"]
            + "\n"
            + "ExecStart="
            + command
            + "\nUMask=0077\nTimeoutStartSec=60\n"
        )
        timer_file.write_text(
            "[Unit]\nDescription=Disposable task 085 schedule\n[Timer]\nOnActiveSec="
            + seconds
            + "\nUnit="
            + name
            + ".service\n"
        )
        units.extend((unit, timer_file))
        run(["systemd-analyze", "--user", "verify", str(unit), str(timer_file)])
        run(["systemctl", "--user", "daemon-reload"])
        run(["systemctl", "--user", "start", name + ".timer"])
        for _ in range(60):
            stamp = run(
                [
                    "systemctl",
                    "--user",
                    "show",
                    name + ".service",
                    "--property=ExecMainExitTimestampMonotonic",
                    "--value",
                ]
            ).stdout.strip()
            if stamp and stamp != b"0":
                break
            sleep(0.25)
        else:
            raise RuntimeError("Disposable timer never executed")
        result = run(
            ["systemctl", "--user", "show", name + ".service", "--property=Result", "--value"]
        ).stdout.strip()
        assert result == b"success"
        log = run(
            ["journalctl", "--user", "-u", name + ".service", "--no-pager", "-o", "cat"]
        ).stdout
        (base / (label + "-timer.log")).write_bytes(log)
        return log.decode()

    try:
        password = token_hex(24)
        private.write_text("POSTGRES_PASSWORD=" + password + "\n")
        postgres, redis = prefix + "-postgres", prefix + "-redis"
        start(
            postgres,
            POSTGRES,
            "--env-file",
            str(private),
            "-p",
            "127.0.0.1::5432",
            "--tmpfs",
            "/var/lib/postgresql/data:rw,size=512m",
        )
        start(redis, REDIS, "-p", "127.0.0.1::6379")
        for _ in range(60):
            if (
                run(
                    ["docker", "exec", postgres, "pg_isready", "-U", "postgres"], allow=True
                ).returncode
                == 0
            ):
                break
            sleep(1)
        env["TEST_DATABASE_ADMIN_URL"] = (
            "postgresql+psycopg://postgres:"
            + password
            + "@127.0.0.1:"
            + port(postgres, "5432/tcp")
            + "/postgres"
        )
        env["TEST_REDIS_URL"] = "redis://127.0.0.1:" + port(redis, "6379/tcp") + "/0"
        suites = [
            "infra/deploy/tests",
            "scripts/tests",
            "backend/tests/unit",
            "backend/tests/contract",
            "backend/tests/integration/test_operations.py",
            "backend/tests/integration/test_analysis_submission.py",
            "backend/tests/integration/test_job_reports.py",
            "backend/tests/integration/test_migration_bundles.py",
            "backend/tests/integration/test_telemetry_ingest.py",
            "backend/tests/integration/test_github_reconciliation.py",
        ]
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-ra", "-c", "backend/pyproject.toml", *suites],
            cwd=root,
            env=env,
            capture_output=True,
            timeout=600,
            check=False,
        )
        (base / "pytest.log").write_bytes(result.stdout + result.stderr)
        if result.returncode:
            raise RuntimeError("Operational regression suite failed; inspect private pytest log")
        # Use an independent migrated database for real user timer/CLI probes.
        sys.path[:0] = [str(root / "backend"), str(root / "infra/deploy")]
        os.environ.update(TEST_DATABASE_ADMIN_URL=env["TEST_DATABASE_ADMIN_URL"])
        import operations
        from app.db.session import Database
        from sqlalchemy import text
        from tests.conftest import disposable_platform_database

        with disposable_platform_database() as platform:
            env["DATABASE_URL"] = platform.runtime.render_as_string(hide_password=False)
            env["MIGRATION_DATABASE_URL"] = platform.migration.render_as_string(hide_password=False)
            env["CELERY_BROKER_URL"] = env["TEST_REDIS_URL"]
            database = Database(platform.migration)
            try:
                with database.session() as db:
                    db.execute(
                        text(
                            "INSERT INTO audit_events(action,target_type,target_id,created_at) "
                            "VALUES ('auth.login_failed','authentication','retention-drill',"
                            "statement_timestamp()-interval '181 days')"
                        )
                    )
                private.write_text("MIGRATION_DATABASE_URL=" + env["MIGRATION_DATABASE_URL"] + "\n")
                assert '"applied"' in timer(
                    "retention",
                    sys.executable + " -m app.jobs.retention --apply --batch 1",
                    environment_file=private,
                )
                with database.session() as db:
                    assert db.scalar(text("SELECT count(*) FROM audit_events")) == 0
                healthy = json.loads(
                    run([sys.executable, "-m", "app.jobs.operational_status"]).stdout
                )
                assert healthy["redis_healthy"] is True
                docker("stop", redis)
                failed = json.loads(
                    run([sys.executable, "-m", "app.jobs.operational_status"]).stdout
                )
                assert failed["redis_healthy"] is False
                codes = operations.evaluate(
                    failed,
                    operations.http_summary([]),
                    host_healthy=True,
                    backup_age=10,
                    retention_healthy=True,
                )
                assert codes == ["broker_unreachable"]
                docker("start", redis)
                # A restarted rootless container may be assigned a new published port.
                env["CELERY_BROKER_URL"] = "redis://127.0.0.1:" + port(redis, "6379/tcp") + "/0"
                for _ in range(30):
                    recovered = json.loads(
                        run([sys.executable, "-m", "app.jobs.operational_status"]).stdout
                    )
                    if recovered["redis_healthy"] is True:
                        break
                    sleep(1)
                else:
                    raise RuntimeError("Redis did not become healthy after restart")
            finally:
                database.close()
        # Positively owned expired guest, a live guest and a foreign container.
        guest_ids = {}
        for role, expiry in (
            ("expired", 0),
            ("active", int((time() + 600) * 1000)),
            ("foreign", 0),
        ):
            name = "mg-rehearsal-" + uuid4().hex
            labels = {
                "com.migrationguard.kind": "rehearsal",
                "com.migrationguard.sandbox-run": str(uuid4()),
                "com.migrationguard.lease": str(uuid4()),
                "com.migrationguard.expires-unix-ms": str(expiry),
            }
            if role == "foreign":
                labels.pop("com.migrationguard.lease")
            args = [
                "run",
                "-d",
                "--name",
                name,
                "--network",
                "none",
                "--read-only",
                "--label",
                "com.migrationguard.operations-fixture=" + prefix,
            ]
            for key, value in labels.items():
                args.extend(("--label", key + "=" + value))
            docker(*args, REDIS, "sh", "-c", "sleep 180")
            containers.append(name)
            guest_ids[role] = name
        cleanup_log = timer(
            "cleanup", sys.executable + " -m tools.runner_controller.cleanup", seconds="100ms"
        )
        assert "Removed 1 expired" in cleanup_log
        assert run(["docker", "inspect", guest_ids["expired"]], allow=True).returncode != 0
        for role in ("active", "foreign"):
            docker("inspect", guest_ids[role])
        # Validate generated platform unit syntax without installing/enabling it.
        spec = importlib.util.spec_from_file_location(
            "install_ops", root / "infra/deploy/install-operations.py"
        )
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        generated = base / "units"
        generated.mkdir(mode=0o700)
        for name, content in installer.unit_files(sys.executable, root, "staging").items():
            (generated / name).write_text(content)
        run(["systemd-analyze", "--user", "verify", *map(str, generated.iterdir())])
        evidence = {
            "verification_only": True,
            "environment": "isolated rootless runner",
            "regression_summary": (base / "pytest.log").read_text().splitlines()[-1],
            "retention_timer": "expired audit row deleted in one bounded run",
            "redis_failure": "detected; recovered after restart",
            "cleanup_timer": "expired guest removed; active and foreign retained",
            "dry_run_alerts": [code for code in operations.CATALOG if code != "runner_health"],
            "owner": operations.OWNER,
            "generated_units_verified": True,
        }
        (base / "verification.json").write_text(json.dumps(evidence, indent=2))
        print(json.dumps(evidence))
    finally:
        for path in units:
            run(["systemctl", "--user", "stop", path.name], allow=True)
            path.unlink(missing_ok=True)
        if units:
            run(["systemctl", "--user", "daemon-reload"])
        for name in containers:
            info = run(["docker", "inspect", name], allow=True)
            if (
                info.returncode == 0
                and json.loads(info.stdout)[0]["Config"]["Labels"].get(
                    "com.migrationguard.operations-fixture"
                )
                == prefix
            ):
                run(["docker", "rm", "-f", "-v", name])
        private.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
