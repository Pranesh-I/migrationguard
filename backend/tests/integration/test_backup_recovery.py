"""Opt-in recovery drill against explicitly labelled, disposable Docker databases."""

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from secrets import token_hex
from time import monotonic, sleep
from uuid import UUID, uuid4

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from psycopg import sql
from redis import Redis
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from app.core.settings import Settings
from app.db.models import AnalysisJob, AuditEvent, OutboxEvent
from app.db.session import Database
from app.jobs.celery_app import ANALYSIS_QUEUE, ANALYSIS_TASK, BROKER_KEY_PREFIX
from app.jobs.dispatcher import dispatch_once
from app.jobs.reconciler import reconcile_once
from app.jobs.worker import process_job
from app.main import create_app
from tests.conftest import disposable_platform_database
from tests.integration.browser import ORIGIN, browser_headers, use_session
from tests.integration.test_analysis_submission import _baseline
from tests.integration.test_job_reports import _upload_job

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("MG_BACKUP_INTEGRATION") != "1",
        reason="Requires opt-in labelled, isolated Docker recovery fixtures and age",
    ),
]


@pytest.fixture
def platform_database():
    with disposable_platform_database() as platform:
        yield platform


@pytest.mark.parametrize("source_environment", ["staging", "production"])
def test_encrypted_clean_restore_recovers_tenant_snapshot_report_and_lost_redis_job(
    client,
    tenants,
    platform_database,
    tmp_path,
    monkeypatch,
    source_environment,
):
    source = os.environ["MG_BACKUP_SOURCE_CONTAINER"]
    target = os.environ["MG_BACKUP_TARGET_CONTAINER"]
    for container in (source, target):
        labels = json.loads(
            subprocess.check_output(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{json .Config.Labels}}",
                    container,
                ]
            )
        )
        assert labels.get("com.migrationguard.backup-verification") == "task083"
    scripts = Path(__file__).resolve().parents[3] / "infra/deploy"
    sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location("backup083", scripts / "backup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tmp_path.chmod(0o700)
    repository = tmp_path / "encrypted"
    repository.mkdir(mode=0o700)
    identity = tmp_path / "identity"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
    identity.chmod(0o600)
    recipient = subprocess.check_output(["age-keygen", "-y", str(identity)]).decode().strip()
    key = Ed25519PrivateKey.generate()
    secret = tmp_path / "signer.pem"
    secret.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    secret.chmod(0o600)
    public = tmp_path / "trusted.pub"
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    public.chmod(0o644)
    target_admin = make_url(os.environ["MG_BACKUP_TARGET_ADMIN_URL"])
    target_name = "mg_restore_" + uuid4().hex
    target_runtime_password, target_migration_password = token_hex(24), token_hex(24)
    admin_dsn = target_admin.set(drivername="postgresql").render_as_string(hide_password=False)
    source_runtime = platform_database.runtime
    source_migration = platform_database.migration
    owner, foreign = tenants
    use_session(client, owner.admin["token"])
    baseline = _baseline(client, owner)
    completed = _upload_job(client, owner)
    database = Database(source_runtime)
    try:
        assert process_job(database, UUID(completed["job_id"]))
        use_session(client, owner.admin["token"])
        status = client.get(completed["status_url"]).json()
        report_url = "/api/v1/reports/" + status["report_id"]
        original_report = client.get(report_url).json()
        pending = client.post(
            completed["status_url"] + "/rerun", headers=browser_headers(client)
        ).json()
        pending_id = UUID(pending["job_id"])
        # Publish a real message, then lose it while retaining PostgreSQL truth.
        monkeypatch.setenv("CELERY_BROKER_URL", os.environ["TEST_REDIS_URL"])
        assert dispatch_once(database).sent == 1
        with Redis.from_url(os.environ["TEST_REDIS_URL"]) as redis:
            assert redis.llen(BROKER_KEY_PREFIX + ANALYSIS_QUEUE) == 1
            redis.delete(BROKER_KEY_PREFIX + ANALYSIS_QUEUE)
        with database.session() as db:
            old = db.scalar(select(func.statement_timestamp())) - timedelta(minutes=5)
            job = db.get(AnalysisJob, pending_id)
            job.updated_at = old
            event = db.scalar(select(OutboxEvent).where(OutboxEvent.job_id == pending_id))
            event.sent_at = old
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            for name, password in [
                (source_runtime.username, target_runtime_password),
                (source_migration.username, target_migration_password),
            ]:
                connection.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(name),
                        sql.Literal(password),
                    )
                )
            connection.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(target_name),
                    sql.Identifier(source_migration.username),
                )
            )
            connection.execute(
                sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(target_name),
                )
            )
            connection.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(target_name),
                    sql.Identifier(source_runtime.username),
                )
            )
        with tempfile.TemporaryDirectory(prefix="mg083-", dir="/dev/shm") as runtime:
            config = {
                "version": 1,
                "environment": source_environment,
                "container": source,
                "database": source_runtime.database,
                "user": make_url(os.environ["TEST_DATABASE_ADMIN_URL"]).username,
                "runtime_dir": runtime,
                "timeout": 90,
                "repository": str(repository),
                "recipient": recipient,
                "signing_key": str(secret),
                "retention_days": 14,
            }
            config_file = tmp_path / "source.json"
            config_file.write_text(json.dumps(config))
            config_file.chmod(0o600)
            config = module.load_config(config_file, source=True)
            point_id = uuid4()
            original_snapshot = module.snapshot

            @contextmanager
            def after_point(value):
                with original_snapshot(value) as point:
                    with database.session() as db:
                        db.add(
                            AuditEvent(
                                id=point_id,
                                action="backup.after_point",
                                target_type="backup",
                                target_id=str(point_id),
                                details={},
                            )
                        )
                    yield point

            monkeypatch.setattr(module, "snapshot", after_point)
            result = module.backup(config)
            monkeypatch.setattr(module, "snapshot", original_snapshot)
            folder = repository / result["backup_id"]
            ciphertext = (folder / "database.dump.age").read_bytes()
            assert ciphertext.startswith(b"age-encryption.org/v1")
            assert b"PGDMP" not in ciphertext and b"tenant-a" not in ciphertext
            assert (folder.stat().st_mode & 0o777) == 0o700
            assert all((p.stat().st_mode & 0o777) == 0o600 for p in folder.iterdir())
            destination = {k: config[k] for k in module.COMMON} | {
                "container": target,
                "database": target_name,
                "user": target_admin.username,
                "role": source_migration.username,
            }
            destination_file = tmp_path / "destination.json"
            destination_file.write_text(json.dumps(destination))
            destination_file.chmod(0o600)
            destination = module.load_config(destination_file, source=False)
            # A signature from the trusted test signer does not bypass age authentication.
            receipt_path = folder / "receipt.json"
            original_receipt = receipt_path.read_bytes()
            damaged = ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
            (folder / "database.dump.age").write_bytes(damaged)
            receipt = json.loads(original_receipt)
            receipt["payload"]["sha256"] = module.sha256(folder / "database.dump.age")
            receipt["signature"] = base64.b64encode(
                key.sign(module.canonical(receipt["payload"]))
            ).decode()
            receipt_path.write_text(json.dumps(receipt))
            with pytest.raises(ValueError, match="authentication"):
                module.restore(destination, folder, identity, public)
            assert module.query(destination, "SELECT to_regclass('public.analysis_jobs');") == ""
            (folder / "database.dump.age").write_bytes(ciphertext)
            receipt_path.write_bytes(original_receipt)
            recovery = module.restore(destination, folder, identity, public)
            with pytest.raises(ValueError, match="nonempty"):
                module.restore(destination, folder, identity, public)
            target_url = source_runtime.set(
                host=target_admin.host,
                port=target_admin.port,
                database=target_name,
                password=target_runtime_password,
            )
            recovered = Database(target_url)
            try:
                with recovered.session() as db:
                    assert db.get(AuditEvent, point_id) is None  # Snapshot excludes later writes.
                    assert db.get(AnalysisJob, pending_id).state == "QUEUED"
                settings = Settings(
                    database_url=target_url.render_as_string(hide_password=False),
                    celery_broker_url=os.environ["TEST_REDIS_URL"],
                    app_origin=ORIGIN,
                )
                with TestClient(create_app(settings), base_url=ORIGIN) as browser:
                    use_session(browser, owner.admin["token"])
                    assert browser.get(report_url).json() == original_report
                    snapshot_url = "/api/v1/snapshots/" + baseline["id"]
                    assert browser.get(snapshot_url).json()["sha256"] == baseline["sha256"]
                    use_session(browser, foreign.admin["token"])
                    assert browser.get(report_url).status_code == 404
                    use_session(browser, owner.admin["token"])
                    assert reconcile_once(recovered).republished == 1
                    assert reconcile_once(recovered).republished == 0
                    assert dispatch_once(recovered).sent == 1
                    with Redis.from_url(os.environ["TEST_REDIS_URL"]) as redis:
                        message = json.loads(redis.lpop(BROKER_KEY_PREFIX + ANALYSIS_QUEUE))
                        assert message["headers"]["task"] == ANALYSIS_TASK
                        assert json.loads(base64.b64decode(message["body"]))[0] == [str(pending_id)]
                    assert process_job(recovered, pending_id)
                    assert not process_job(recovered, pending_id)
                    assert browser.get(pending["status_url"]).json()["state"] == "COMPLETED"
            finally:
                recovered.close()

            # A real pg_dump failure must not publish or prune a backup.
            @contextmanager
            def invalid_snapshot(value):
                with original_snapshot(value) as point:
                    yield point | {"snapshot": "00000000-00000000-0"}

            monkeypatch.setattr(module, "snapshot", invalid_snapshot)
            with pytest.raises((RuntimeError, BrokenPipeError)):
                module.backup(config)
            assert sorted(p.name for p in repository.iterdir()) == [folder.name]
            # Exercise the real CLI through a disposable user timer, not a mock scheduler.
            timer_unit = "mg083-backup-" + uuid4().hex
            runtime_bus = "/run/user/" + str(os.getuid())
            timer_env = dict(
                os.environ,
                XDG_RUNTIME_DIR=runtime_bus,
                DBUS_SESSION_BUS_ADDRESS="unix:path=" + runtime_bus + "/bus",
            )
            try:
                subprocess.run(
                    [
                        "systemd-run",
                        "--user",
                        "--collect",
                        "--unit=" + timer_unit,
                        "--on-active=1s",
                        "--timer-property=AccuracySec=1s",
                        "--property=Type=oneshot",
                        "--setenv=DOCKER_HOST=" + os.environ["DOCKER_HOST"],
                        sys.executable,
                        str(scripts / "backup.py"),
                        "backup",
                        "--config",
                        str(config_file),
                    ],
                    env=timer_env,
                    capture_output=True,
                    check=True,
                )
                deadline = monotonic() + 45
                while monotonic() < deadline:
                    created = [
                        p
                        for p in repository.iterdir()
                        if module.BACKUP_ID.fullmatch(p.name) and p != folder
                    ]
                    if created:
                        module.verified_receipt(created[0], key.public_key())
                        break
                    sleep(0.25)
                else:
                    pytest.fail("Scheduled backup did not publish a verified artifact")
            finally:
                subprocess.run(
                    ["systemctl", "--user", "stop", timer_unit + ".timer", timer_unit + ".service"],
                    env=timer_env,
                    capture_output=True,
                )
            evidence = {
                **result,
                **recovery,
                "environment": source_environment,
                "tenant_verified": True,
                "snapshot_verified": True,
                "report_verified": True,
                "cross_tenant_isolation": True,
                "pending_job_recovered_after_redis_loss": True,
                "consistent_exported_snapshot": True,
                "tamper_rejected_before_restore": True,
                "nonempty_target_rejected": True,
                "failed_dump_not_published": True,
                "scheduled_timer_backup_verified": True,
            }
            Path(os.environ["MG_BACKUP_EVIDENCE"]).write_text(json.dumps(evidence, indent=2) + "\n")
            Path(os.environ["MG_BACKUP_EVIDENCE"]).with_name(
                source_environment + "-recovery-evidence.json"
            ).write_text(json.dumps(evidence, indent=2) + "\n")
            artifacts = Path(os.environ["MG_BACKUP_ARTIFACTS"])
            artifacts.mkdir(mode=0o700, exist_ok=True)
            shutil.copytree(folder, artifacts / folder.name)
            shutil.copyfile(public, artifacts / "trusted.pub")
            shutil.copyfile(public, artifacts / (source_environment + ".trusted.pub"))
    finally:
        database.close()
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(target_name),
                )
            )
            for name in (source_runtime.username, source_migration.username):
                connection.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))
