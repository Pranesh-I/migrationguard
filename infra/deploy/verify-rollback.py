"""Rehearse task 084 on a disposable rootless stack, never an installed platform.

Requires the cached task 081 application images, PostgreSQL, Redis and registry:3.
Only the temporary, credential-free registry uses loopback HTTP. Application smoke
uses HTTPS with a private fixture CA, without modifying host certificate trust.
"""

import argparse
import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infra/deploy"))
import rollback  # noqa: E402

BACKEND = (
    "migrationguard-release/backend@sha256:"
    "469116b5c4953c53f27fd074bb51d7463569383ef804e9cac32042d579fe0284"
)
WEB = (
    "migrationguard-release/web@sha256:"
    "270dd2c43e7e1722b40efded2c106241aa81f006aa9a9f9e11a8e133dea80c78"
)
POSTGRES = "postgres@sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585"
REDIS = "redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
REGISTRY = "registry@sha256:66d78699d82f4e3d727920a71d4eea2fca96629a9179a92e3e5374c93283fdf5"
HEAD = "0016_github_check_outbox"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() == 0 or not os.environ.get("DOCKER_HOST", "").startswith("unix:///run/user/"):
        parser.error("Use a rootless rehearsal runner, never the platform daemon")
    base = args.workspace.resolve()
    if base == ROOT or ROOT in base.parents:
        parser.error("Use a private verification workspace outside the checkout")
    os.umask(0o077)
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    rollback.protected(base, directory=True)
    prefix = "mg084-" + uuid4().hex[:12]
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("GITHUB_") and k not in {"GH_TOKEN", "RUNNER_TOKEN"}
    }
    images = []
    registry = prefix + "-registry"
    compose_file = base / "compose.json"
    secrets_file = base / "secrets.env"
    project_started = False
    command_number = 0

    def run(command, **kwargs):
        nonlocal command_number
        command_number += 1
        result = subprocess.run(command, env=env, capture_output=True, timeout=240, **kwargs)
        if result.returncode:
            (base / "last-command.stderr").write_bytes(result.stderr)
            (base / f"command-{command_number}.stderr").write_bytes(result.stderr)
            raise RuntimeError("Rehearsal command failed; inspect private stderr")
        return result.stdout

    def docker(*command):
        return run(["docker", *command]).decode().strip()

    def compose(environment, release):
        assert environment == "staging"
        return [
            "docker",
            "compose",
            "-p",
            prefix,
            "--env-file",
            str(secrets_file),
            "--env-file",
            str(release),
            "-f",
            str(compose_file),
        ]

    try:
        for reference in (BACKEND, WEB, POSTGRES, REDIS, REGISTRY):
            docker("image", "inspect", reference)  # Offline prerequisite; never pull mutable tags.
        if (
            json.loads(docker("image", "inspect", "migrationguard-release/web:build"))[0]["Id"]
            != json.loads(docker("image", "inspect", WEB))[0]["Id"]
        ):
            raise ValueError("Cached build tag must match the pinned fixture base")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        origin = f"https://localhost:{port}"
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, "MigrationGuard rollback fixture")]
        )
        now = datetime.now(UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256())
        )
        context = base / "images"
        context.mkdir(mode=0o700)
        ca = context / "fixture.crt"
        ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (context / "fixture.key").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        env["SSL_CERT_FILE"] = str(ca)
        os.environ["SSL_CERT_FILE"] = str(ca)  # urlopen uses default certificate verification.
        docker(
            "run",
            "-d",
            "--name",
            registry,
            "--label",
            "com.migrationguard.rollback-fixture=" + prefix,
            "-p",
            "127.0.0.1::5000",
            REGISTRY,
        )
        ports = json.loads(docker("inspect", registry))[0]["NetworkSettings"]["Ports"]
        repo = "127.0.0.1:" + ports["5000/tcp"][0]["HostPort"] + "/" + prefix + "/web"
        backend_repo = repo.removesuffix("/web") + "/backend"
        backend_tag = backend_repo + ":fixture"
        images.append(backend_tag)
        docker("tag", BACKEND, backend_tag)
        docker("push", backend_tag)
        backend_ref = next(
            ref
            for ref in json.loads(docker("image", "inspect", backend_tag))[0]["RepoDigests"]
            if ref.startswith(backend_repo + "@sha256:")
        )
        labels = json.loads(docker("image", "inspect", BACKEND))[0]["Config"]["Labels"]
        manifests = []
        for variant in ("previous", "candidate"):
            nginx = (
                "server { listen 8443 ssl; server_name localhost; "
                "ssl_certificate /etc/nginx/fixture.crt; "
                "ssl_certificate_key /etc/nginx/fixture.key; "
                "root /usr/share/nginx/html; access_log off; "
                "location = /readyz { "
                + ("return 503;" if variant == "candidate" else "proxy_pass http://api:8000;")
                + " } location ~ ^/(healthz|api/v1(?:/|$)) { proxy_pass http://api:8000; "
                "proxy_set_header Host $http_host; proxy_set_header X-Forwarded-Proto https; } "
                "location / { try_files $uri $uri/ /index.html; } }"
            )
            (context / "default.conf").write_text(nginx)
            (context / "Dockerfile").write_text(
                "FROM migrationguard-release/web:build\n"
                "COPY default.conf /etc/nginx/conf.d/default.conf\n"
                "COPY fixture.crt fixture.key /etc/nginx/\n"
                "HEALTHCHECK CMD nginx -t\n"
            )
            tag = repo + ":" + variant
            images.append(tag)
            docker("build", "--pull=false", "-t", tag, str(context))
            docker("push", tag)
            references = json.loads(docker("image", "inspect", tag))[0]["RepoDigests"]
            web = next(ref for ref in references if ref.startswith(repo + "@sha256:"))
            manifests.append(
                {
                    "verification_only": True,
                    "tag": labels["org.opencontainers.image.version"],
                    "commit": labels["org.opencontainers.image.revision"],
                    "migration_head": HEAD,
                    "images": {"backend": backend_ref, "web": web},
                }
            )
        target, failed = manifests
        for name, manifest in zip(("previous", "candidate"), manifests, strict=True):
            (base / (name + "-manifest.json")).write_bytes(rollback.canonical(manifest))
        passwords = {role: token_hex(24) for role in ("ADMIN", "RUNTIME", "MIGRATION")}
        secrets_file.write_text(
            "".join(f"PLATFORM_{role}_PASSWORD={value}\n" for role, value in passwords.items())
        )
        runtime_url = "postgresql+psycopg://migrationguard_runtime:${PLATFORM_RUNTIME_PASSWORD}@platform-db:5432/migrationguard"
        application_env = {
            "DATABASE_URL": runtime_url,
            "CELERY_BROKER_URL": "redis://redis:6379/0",
            "APP_ORIGIN": origin,
        }
        common = {
            "image": "${BACKEND_IMAGE}",
            "pull_policy": "never",
            "environment": application_env,
            "labels": {"com.migrationguard.rollback-fixture": prefix},
        }
        roles = base / "10-roles.sh"
        roles.write_bytes((ROOT / "infra/postgres/10-platform-roles.sh").read_bytes())
        roles.chmod(0o444)  # Public initializer must be readable by the container's postgres UID.
        services = {
            "platform-db": {
                "image": POSTGRES,
                "environment": {
                    "POSTGRES_DB": "migrationguard",
                    "POSTGRES_USER": "migrationguard_admin",
                    "POSTGRES_PASSWORD": "${PLATFORM_ADMIN_PASSWORD}",
                    "PLATFORM_RUNTIME_PASSWORD": "${PLATFORM_RUNTIME_PASSWORD}",
                    "PLATFORM_MIGRATION_PASSWORD": "${PLATFORM_MIGRATION_PASSWORD}",
                },
                "tmpfs": ["/var/lib/postgresql/data:rw,size=256m"],
                "volumes": [str(roles) + ":/docker-entrypoint-initdb.d/10-roles.sh:ro"],
                "healthcheck": {
                    "test": [
                        "CMD",
                        "pg_isready",
                        "-U",
                        "migrationguard_admin",
                        "-d",
                        "migrationguard",
                    ],
                    "interval": "2s",
                    "retries": 40,
                },
            },
            "redis": {
                "image": REDIS,
                "command": ["redis-server", "--save", "", "--appendonly", "no"],
            },
            "api": {
                **common,
                "command": [
                    "uvicorn",
                    "app.main:create_app",
                    "--factory",
                    "--host",
                    "0.0.0.0",
                    "--no-access-log",
                    "--forwarded-allow-ips=*",
                ],
                "healthcheck": {
                    "test": [
                        "CMD",
                        "python",
                        "-c",
                        "from urllib.request import urlopen;urlopen('http://localhost:8000/readyz').close()",
                    ],
                    "interval": "2s",
                    "retries": 40,
                },
            },
            "worker": {
                **common,
                "command": [
                    "celery",
                    "-A",
                    "app.jobs.celery_app:celery_app",
                    "worker",
                    "--concurrency=1",
                    "--loglevel=WARNING",
                ],
            },
            "dispatcher": {**common, "command": ["python", "-m", "app.jobs.dispatch_service"]},
            "migrate": {
                "image": "${BACKEND_IMAGE}",
                "profiles": ["tools"],
                "environment": {
                    "MIGRATION_DATABASE_URL": "postgresql+psycopg://migrationguard_migrator:${PLATFORM_MIGRATION_PASSWORD}@platform-db:5432/migrationguard"
                },
            },
            "web": {
                "image": "${WEB_IMAGE}",
                "ports": [f"127.0.0.1:{port}:8443"],
                "healthcheck": {"test": ["CMD", "nginx", "-t"], "interval": "2s", "retries": 40},
            },
        }
        for service in services.values():
            service["labels"] = {"com.migrationguard.rollback-fixture": prefix}
        compose_file.write_text(json.dumps({"services": services}))
        host = rollback.load_host()
        host.compose = compose
        # Operator QA injects only fixture addressing; the installed root CLI exposes no override.
        original_execute = host.execute
        host.execute = lambda command, **kwargs: original_execute(command, **{**kwargs, "env": env})
        host.application_origin = lambda environment: origin
        previous_env = base / "previous.env"
        previous_env.write_bytes(rollback.release_environment(target))
        commands = compose("staging", previous_env)
        project_started = True
        run(commands + ["up", "-d", "--wait", "--wait-timeout", "120", "platform-db", "redis"])
        state = base / "releases"
        state.mkdir(mode=0o700)
        target_sha = hashlib.sha256(rollback.canonical(target)).hexdigest()
        failed_sha = hashlib.sha256(rollback.canonical(failed)).hexdigest()
        signing_key = Ed25519PrivateKey.generate()
        previous = host.apply_verified(target, target_sha, "staging", 84, state=state)
        receipt = {
            "payload": previous,
            "signature": base64.b64encode(signing_key.sign(rollback.canonical(previous))).decode(),
        }
        pointer = base / "current-release.env"
        (base / "receipt-public-key.pem").write_bytes(
            signing_key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )
        (base / "previous-receipt.json").write_bytes(rollback.canonical(receipt))
        host.private_write(pointer, rollback.release_environment(target))
        database = {
            "container": prefix + "-platform-db-1",
            "database": "migrationguard",
            "user": "migrationguard_admin",
        }
        client = httpx.Client(base_url=origin, verify=str(ca), trust_env=False)

        def request(method, path, body=None, status=200):
            headers = {}
            if method == "POST":
                csrf = client.get("/api/v1/auth/csrf")
                csrf.raise_for_status()
                headers = {"Origin": origin, "X-CSRF-Token": csrf.json()["csrf_token"]}
            response = client.request(method, path, json=body, headers=headers)
            assert response.status_code == status, (path, response.status_code)
            return response.json()

        suffix = uuid4().hex
        account = request(
            "POST",
            "/api/v1/auth/register",
            {
                "email": suffix + "@example.test",
                "password": token_hex(24),
                "org_slug": "rollback-" + suffix,
            },
            status=201,
        )
        me = request("GET", "/api/v1/auth/me")
        project_path = "/api/v1/orgs/rollback-" + suffix + "/projects"
        project = request("POST", project_path, {"slug": "before-rollback"}, status=201)
        assert request("GET", "/api/v1/projects/" + project["id"]) == project
        before_count = rollback.query(database, "SELECT count(*) FROM public.users;")
        plan = {
            "schema_version": 1,
            "environment": "staging",
            "failed_manifest_sha256": failed_sha,
            "target_manifest_sha256": target_sha,
            "expected_database_revision": HEAD,
            "decision": "same_revision",
            "reviewed_by": "task084-isolated-drill",
            "reviewed_at": datetime.now(UTC).isoformat(),
            "rationale": "Same-schema fixture; authenticated routes and retained account tested",
            "backward_compatibility_verified": True,
        }
        try:
            host.apply_verified(failed, failed_sha, "staging", 84, state=state)
        except Exception:
            assert client.get("/readyz").status_code == 503
        else:
            raise AssertionError("Candidate must fail the real HTTPS smoke")
        assert pointer.read_bytes() == rollback.release_environment(target)
        candidate_refs = host.running_images(compose("staging", state / failed_sha / "release.env"))
        assert candidate_refs["web"] == failed["images"]["web"]
        run(compose("staging", state / failed_sha / "release.env") + ["stop", "dispatcher"])
        result = rollback.rollback_verified(
            host,
            failed,
            failed_sha,
            target,
            target_sha,
            receipt,
            signing_key,
            plan,
            database,
            state=state,
            current_pointer=pointer,
            origin=origin,
        )
        assert request("GET", "/api/v1/auth/me") == me
        assert client.get("/readyz").status_code == 200
        assert request("GET", "/api/v1/projects/" + project["id"]) == project
        request("POST", project_path, {"slug": "after-same-revision"}, status=201)
        assert rollback.query(database, "SELECT count(*) FROM public.users;") == before_count
        same_result = result["payload"]
        # Recreate a failed candidate, then simulate an explicitly additive forward revision.
        host.replace_services(compose("staging", state / failed_sha / "release.env"), failed)
        with rollback.snapshot(database):
            rollback.query(
                database,
                "ALTER TABLE public.users ADD COLUMN rollback_probe text; "
                "UPDATE migration_meta.alembic_version SET version_num='0017_rollback_probe';",
            )
        additive = {**failed, "migration_head": "0017_rollback_probe"}
        additive_sha = hashlib.sha256(rollback.canonical(additive)).hexdigest()
        additive_plan = {
            **plan,
            "failed_manifest_sha256": additive_sha,
            "expected_database_revision": "0017_rollback_probe",
            "decision": "additive_compatible",
            "rationale": (
                "Fixture adds one nullable unused column; old application routes "
                "verified with forward revision retained"
            ),
        }
        result = rollback.rollback_verified(
            host,
            additive,
            additive_sha,
            target,
            target_sha,
            receipt,
            signing_key,
            additive_plan,
            database,
            state=state,
            current_pointer=pointer,
            origin=origin,
        )
        assert request("GET", "/api/v1/auth/me") == me
        assert (
            rollback.query(
                database,
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name='users' AND column_name='rollback_probe';",
            )
            == "1"
        )
        additive_result = result["payload"]
        assert request("GET", "/api/v1/projects/" + project["id"]) == project
        request("POST", project_path, {"slug": "after-additive"}, status=201)
        assert len(request("GET", project_path)["items"]) == 3
        # Incompatible review must leave every running container and release pointer untouched.
        before_refs = host.running_images(commands)
        before_pointer = pointer.read_bytes()
        before_containers = run(commands + ["ps", "--all", "-q"])
        incompatible = {
            **additive_plan,
            "decision": "maintenance_restore_required",
            "backward_compatibility_verified": False,
            "rationale": "Destructive-change review requires task083 maintenance/restore",
        }
        try:
            rollback.rollback_verified(
                host,
                additive,
                additive_sha,
                target,
                target_sha,
                receipt,
                signing_key,
                incompatible,
                database,
                state=state,
                current_pointer=pointer,
                origin=origin,
            )
        except rollback.MaintenanceRequired:
            pass
        else:
            raise AssertionError("Incompatible rollback must be denied")
        assert (
            host.running_images(commands) == before_refs and pointer.read_bytes() == before_pointer
        )
        events = list((state / "rollback-events").glob("*.json"))
        assert run(commands + ["ps", "--all", "-q"]) == before_containers
        statuses = []
        for path in events:
            if path.name.startswith("plan-"):
                continue
            event = json.loads(path.read_text())
            signing_key.public_key().verify(
                base64.b64decode(event["signature"]), rollback.canonical(event["payload"])
            )
            statuses.append(event["payload"]["status"])
        assert statuses.count("restored") == 2 and statuses.count("maintenance_required") == 1
        evidence = {
            "verification_only": True,
            "environment": "isolated staging rehearsal",
            "recorded_at": datetime.now(UTC).isoformat(),
            "candidate_https_status": 503,
            "same_revision": same_result,
            "additive_compatible": additive_result,
            "maintenance_refused": True,
            "signed_event_statuses": sorted(statuses),
            "authenticated_account_preserved": account["id"] == me["id"],
            "database_user_count_preserved": True,
            "tls_verified": True,
            "stopped_dispatcher_restarted": True,
            "project_read_write_after_both_rollbacks": True,
            "incompatible_container_ids_unchanged": True,
            "application_images": manifests,
        }
        (base / "verification.json").write_text(json.dumps(evidence, indent=2) + "\n")
        print(json.dumps(evidence))
        client.close()
    except Exception:
        if project_started:
            try:
                (base / "failed-stack.log").write_bytes(
                    run(
                        compose("staging", base / "previous.env")
                        + ["logs", "--no-color", "--tail", "100"]
                    )
                )
            except RuntimeError:
                pass
        raise
    finally:
        if project_started:
            # Exact random project and explicit file only; no shared Docker prune.
            run(
                compose("staging", base / "previous.env")
                + ["down", "--volumes", "--remove-orphans"]
            )
        try:
            info = json.loads(docker("inspect", registry))[0]
            if info["Config"]["Labels"].get("com.migrationguard.rollback-fixture") == prefix:
                docker("rm", "-f", "-v", registry)
        except (RuntimeError, json.JSONDecodeError):
            pass
        for image in images:
            try:
                docker("image", "rm", image)
            except RuntimeError:
                pass
        secrets_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
