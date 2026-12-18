"""Restricted host gateway: independently verify, migrate under a lock, apply and sign."""

import base64
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from time import sleep
from urllib.request import urlopen

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from delivery import GitHub, verify_delivery_job, verify_release  # noqa: E402

STATE = Path("/var/lib/migrationguard/releases")
CONFIG = Path("/etc/migrationguard/delivery-policy.json")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def private_write(path, content):
    descriptor, name = tempfile.mkstemp(prefix=".delivery-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def verify_staging(receipt, public_key, manifest, sha):
    payload = receipt["payload"]
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
        base64.b64decode(receipt["signature"], validate=True),
        canonical(payload),
    )
    if (
        payload["environment"] != "staging"
        or payload["manifest_sha256"] != sha
        or payload["images"] != manifest["images"]
        or payload["commit"] != manifest["commit"]
        or payload["migration_revision"] != manifest["migration_head"]
        or payload["smoke"] != "passed"
    ):
        raise ValueError("Production requires the same successfully staged manifest")


def execute(args, *, env=None, data=None, timeout=600):
    result = subprocess.run(
        args, input=data, capture_output=True, timeout=timeout, env=env, check=False
    )
    if result.returncode:
        raise RuntimeError("Delivery operation failed")
    return result.stdout


def compose(environment, release_env):
    args = [
        "docker",
        "compose",
        "--project-directory",
        str(ROOT),
        "--env-file",
        "/etc/migrationguard/secrets/platform.env",
        "--env-file",
        str(release_env),
        "-p",
        "mg-" + environment,
    ]
    for path in (
        "compose.yaml",
        "infra/deploy/compose.host.yaml",
        "infra/deploy/compose.broker.yaml",
        "compose.github.yaml",
        "infra/deploy/compose.ops.yaml",
        "infra/deploy/compose.delivery.yaml",
    ):
        args += ["-f", str(ROOT / path)]
    if environment == "staging":
        args += ["--profile", "github"]
    return args


MIGRATE = r"""
import json,sys
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine,text
from sqlalchemy.pool import NullPool
from app.core.settings import Settings,postgres_url
revision=sys.argv[1]
engine=create_engine(postgres_url(Settings().migration_database_url),poolclass=NullPool,hide_parameters=True)
try:
 with engine.connect() as lock:
  lock.execute(text("SET lock_timeout = '30s'"))
  lock.execute(text("SELECT pg_advisory_lock(7282082)"))
  try:
   command.upgrade(Config('alembic.ini'),revision)
   rows=lock.execute(text('SELECT version_num FROM migration_meta.alembic_version'))
   actual=rows.scalars().all()
   assert actual==[revision]
   print(json.dumps({'revision':revision,'advisory_lock':True}))
  finally:
   lock.execute(text('SELECT pg_advisory_unlock(7282082)'))
finally:engine.dispose()
"""


def application_origin(environment):
    return f"https://{environment}.migrationguard.test"


def ensure_images(manifest, *, env=None, pull=False):
    for reference in manifest["images"].values():
        if pull:
            execute(["docker", "pull", reference], env=env)
        image = json.loads(execute(["docker", "image", "inspect", reference], env=env))[0]
        labels = image["Config"].get("Labels") or {}
        if (
            image["Architecture"] != "amd64"
            or image["Os"] != "linux"
            or labels.get("org.opencontainers.image.revision") != manifest["commit"]
            or labels.get("org.opencontainers.image.version") != manifest["tag"]
            or labels.get("org.opencontainers.image.source")
            != "https://github.com/Pranesh-I/migrationguard"
        ):
            raise ValueError("Pinned image source differs")


def platform_services(commands):
    services = ["api", "worker", "dispatcher", "web"]
    if "--profile" in commands and commands[commands.index("--profile") + 1] == "github":
        services.append("github-reconciler")
    return services


def running_images(commands, *, env=None, require_running=True):
    result = {}
    for service in platform_services(commands):
        container = execute(commands + ["ps", "--all", "-q", service], env=env).decode().strip()
        if not container:
            raise ValueError("Expected an existing platform service")
        info = json.loads(execute(["docker", "inspect", container], env=env))[0]
        if require_running and not info["State"]["Running"]:
            raise ValueError("Platform service is not running")
        result[service] = info["Config"]["Image"]
    return result


def replace_services(commands, manifest, *, env=None):
    execute(
        commands
        + [
            "up",
            "-d",
            "--no-build",
            "--no-deps",
            "--wait",
            "--wait-timeout",
            "120",
        ] + platform_services(commands),
        env=env,
    )
    actual = running_images(commands, env=env)
    for service, reference in actual.items():
        role = "web" if service == "web" else "backend"
        if reference != manifest["images"][role]:
            raise ValueError("Running service is not pinned to the requested image")


def smoke_services(commands, origin, *, env=None):
    with urlopen(origin + "/readyz", timeout=10) as response:
        ready = json.loads(response.read(4096))
    if ready.get("checks") != {"postgresql": True, "redis": True}:
        raise ValueError("Dependency smoke failed")
    with urlopen(origin + "/", timeout=10) as response:
        if response.status != 200 or b"MigrationGuard" not in response.read(262144):
            raise ValueError("Frontend smoke failed")
    for attempt in range(6):
        try:
            execute(
                commands
                + [
                    "exec",
                    "-T",
                    "worker",
                    "python",
                    "-c",
                    "from app.jobs.celery_app import celery_app; "
                    "assert celery_app.control.ping(timeout=5)",
                ],
                env=env,
            )
            break
        except RuntimeError:
            if attempt == 5:
                raise
            sleep(2)


def apply_verified(manifest, sha, environment, run_id, *, token=None, state=STATE):
    if not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise ValueError("Invalid release state identity")
    if not re.fullmatch(r"[a-z0-9_]{1,128}", manifest["migration_head"]):
        raise ValueError("Invalid migration revision")
    folder = state / sha
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_write(folder / "manifest.json", json.dumps(manifest, indent=2).encode())
    release_env = folder / "release.env"
    private_write(
        release_env,
        (
            f"BACKEND_IMAGE={manifest['images']['backend']}\n"
            f"WEB_IMAGE={manifest['images']['web']}\n"
            f"MIGRATION_HEAD={manifest['migration_head']}\n"
        ).encode(),
    )
    commands = compose(environment, release_env)
    with tempfile.TemporaryDirectory(prefix="migrationguard-registry-") as temporary:
        env = dict(os.environ, DOCKER_CONFIG=temporary)
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "RUNNER_TOKEN"):
            env.pop(key, None)
        if token:
            execute(
                ["docker", "login", "ghcr.io", "--username", "Pranesh-I", "--password-stdin"],
                env=env,
                data=token.encode(),
            )
        try:
            ensure_images(manifest, env=env, pull=True)
            execute(commands + ["config", "--quiet"], env=env)
            # Nothing replaces API/worker/web containers before the locked upgrade succeeds.
            result = execute(
                commands
                + [
                    "run",
                    "--rm",
                    "-T",
                    "--no-deps",
                    "migrate",
                    "python",
                    "-c",
                    MIGRATE,
                    manifest["migration_head"],
                ],
                env=env,
            )
            migration = json.loads(result.decode().splitlines()[-1])
            if migration != {"revision": manifest["migration_head"], "advisory_lock": True}:
                raise ValueError("Migration did not reach its locked revision")
            replace_services(commands, manifest, env=env)
            smoke_services(commands, application_origin(environment), env=env)
        finally:
            if token:
                execute(["docker", "logout", "ghcr.io"], env=env)
    return {
        "schema_version": 1,
        "environment": environment,
        "manifest_sha256": sha,
        "tag": manifest["tag"],
        "commit": manifest["commit"],
        "images": manifest["images"],
        "migration_revision": manifest["migration_head"],
        "smoke": "passed",
        "workflow_run_id": run_id,
        "deployed_at": datetime.now(UTC).isoformat(),
    }


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise SystemExit("Use the restricted no-argument delivery gateway")
    config = json.loads(CONFIG.read_text())
    environment = Path("/etc/migrationguard/environment").read_text().strip()
    raw = sys.stdin.buffer.read(131073)
    if len(raw) > 131072:
        raise SystemExit("Delivery request too large")
    request = json.loads(raw)
    if (
        set(request)
        != {
            "environment",
            "tag",
            "manifest_sha256",
            "staging_receipt",
            "token",
            "workflow_run_id",
            "workflow_attempt",
        }
        or request["environment"] != environment
    ):
        raise SystemExit("Delivery context differs from this host")
    client = GitHub(request["token"])
    verify_delivery_job(
        client, request["workflow_run_id"], request["workflow_attempt"], environment
    )
    manifest, sha = verify_release(client, request["tag"], request["manifest_sha256"])
    if environment == "production":
        verify_staging(
            request["staging_receipt"], config["staging_receipt_public_key"], manifest, sha
        )
    with open("/run/lock/migrationguard-delivery.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        payload = apply_verified(
            manifest, sha, environment, request["workflow_run_id"], token=request["token"]
        )
        key = serialization.load_pem_private_key(Path(config["receipt_key"]).read_bytes(), None)
        receipt = {
            "payload": payload,
            "signature": base64.b64encode(key.sign(canonical(payload))).decode(),
        }
        private_write(STATE / sha / "receipt.json", json.dumps(receipt, indent=2).encode())
        private_write(
            Path("/etc/migrationguard/current-release.env"),
            (STATE / sha / "release.env").read_bytes(),
        )
        print(json.dumps(receipt))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Delivery denied or failed; previous release pointer retained", file=sys.stderr)
        raise SystemExit(1)
