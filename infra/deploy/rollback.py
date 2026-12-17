"""Operator-only application rollback to a signed, previously successful image manifest."""

import argparse
import base64
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infra/deploy"))
sys.path.insert(0, str(ROOT / "scripts"))
from backup import canonical, protected, query, sha256, snapshot, sync_directory  # noqa: E402
from delivery import validate_manifest  # noqa: E402

PLAN_KEYS = {
    "schema_version",
    "environment",
    "failed_manifest_sha256",
    "target_manifest_sha256",
    "expected_database_revision",
    "decision",
    "reviewed_by",
    "reviewed_at",
    "rationale",
    "backward_compatibility_verified",
}


class MaintenanceRequired(ValueError):
    """An image rollback is unsafe; preserve the deployment for maintenance/recovery."""


def load_host():
    spec = importlib.util.spec_from_file_location(
        "rollback_host", ROOT / "infra/deploy/apply-delivery.py"
    )
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    return host


def validate_plan(plan, environment, failed_sha, target_sha):
    if (
        set(plan) != PLAN_KEYS
        or type(plan["schema_version"]) is not int
        or plan["schema_version"] != 1
        or plan["environment"] != environment
        or environment not in {"staging", "production"}
        or plan["failed_manifest_sha256"] != failed_sha
        or plan["target_manifest_sha256"] != target_sha
        or failed_sha == target_sha
        or not all(re.fullmatch(r"[a-f0-9]{64}", value) for value in (failed_sha, target_sha))
        or not re.fullmatch(r"[a-z0-9_]{1,128}", plan["expected_database_revision"])
        or plan["decision"]
        not in {"same_revision", "additive_compatible", "maintenance_restore_required"}
        or not isinstance(plan["reviewed_by"], str)
        or not 1 <= len(plan["reviewed_by"]) <= 128
        or not isinstance(plan["rationale"], str)
        or not 1 <= len(plan["rationale"]) <= 1024
        or type(plan["backward_compatibility_verified"]) is not bool
        or datetime.fromisoformat(plan["reviewed_at"]).tzinfo is None
    ):
        raise ValueError("Rollback requires a bounded, environment-specific reviewed plan")


def compatible(plan, observed, target, failed):
    if observed != plan["expected_database_revision"]:
        raise MaintenanceRequired("Database revision changed after compatibility review")
    if plan["decision"] == "maintenance_restore_required":
        raise MaintenanceRequired("Maintenance/restore is required for this schema change")
    if not plan["backward_compatibility_verified"]:
        raise MaintenanceRequired("Application/data backward compatibility is not confirmed")
    if plan["decision"] == "same_revision" and observed != target["migration_head"]:
        raise MaintenanceRequired("Previous application expects a different schema revision")
    if plan["decision"] == "additive_compatible" and (
        observed == target["migration_head"] or observed != failed["migration_head"]
    ):
        raise MaintenanceRequired("Reviewed additive migration does not match the active schema")


def verify_target(receipt, public_key, manifest, sha, environment):
    payload = receipt["payload"]
    public_key.verify(base64.b64decode(receipt["signature"], validate=True), canonical(payload))
    if (
        payload.get("schema_version") != 1
        or payload.get("environment") != environment
        or payload.get("manifest_sha256") != sha
        or payload.get("tag") != manifest["tag"]
        or payload.get("commit") != manifest["commit"]
        or payload.get("images") != manifest["images"]
        or payload.get("migration_revision") != manifest["migration_head"]
        or payload.get("smoke") != "passed"
    ):
        raise ValueError("Rollback target is not this host's exact successful signed release")


def release_environment(manifest):
    return (
        f"BACKEND_IMAGE={manifest['images']['backend']}\n"
        f"WEB_IMAGE={manifest['images']['web']}\n"
        f"MIGRATION_HEAD={manifest['migration_head']}\n"
    ).encode()


def record_event(directory, key, payload):
    receipt = {
        "payload": payload,
        "signature": base64.b64encode(key.sign(canonical(payload))).decode(),
    }
    path = directory / (payload["attempt_id"] + "-" + payload["status"] + ".json")
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(canonical(receipt) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(directory)
    return receipt


def rollback_verified(
    host,
    failed,
    failed_sha,
    target,
    target_sha,
    target_receipt,
    key,
    plan,
    database,
    *,
    state,
    current_pointer,
    origin=None,
):
    """Apply an operator-verified input; the root CLI has no provenance bypass flags."""
    environment = plan["environment"]
    validate_plan(plan, environment, failed_sha, target_sha)
    verify_target(target_receipt, key.public_key(), target, target_sha, environment)
    protected(state, directory=True)
    events = state / "rollback-events"
    events.mkdir(mode=0o700, exist_ok=True)
    protected(events, directory=True)
    plan_id = hashlib.sha256(canonical(plan)).hexdigest()
    plan_file = events / ("plan-" + plan_id + ".json")
    if not plan_file.exists():
        descriptor = os.open(plan_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(canonical(plan))
            stream.flush()
            os.fsync(stream.fileno())
        sync_directory(events)
    if sha256(protected(plan_file)) != plan_id:
        raise ValueError("Preserved compatibility plan differs")
    start = monotonic()
    common = {
        "schema_version": 1,
        "attempt_id": uuid4().hex,
        "environment": environment,
        "failed_manifest_sha256": failed_sha,
        "target_manifest_sha256": target_sha,
        "compatibility_plan_sha256": plan_id,
        "decision": plan["decision"],
        "reviewed_by": plan["reviewed_by"],
        "target_images": target["images"],
        "target_release_revision": target["migration_head"],
    }

    def record(status, **details):
        return record_event(
            events,
            key,
            {**common, "status": status, "recorded_at": datetime.now(UTC).isoformat(), **details},
        )

    record("started")
    observed = None
    try:
        # The same PostgreSQL advisory lock serializes delivery migrations,
        # backups and this complete rollback decision/smoke window.
        with snapshot(database) as point:
            observed = point["revision"]
            compatible(plan, observed, target, failed)
            record("compatible", database_revision=observed)
            host.ensure_images(target, pull=False)  # Cached digest only; never rebuild/pull tags.
            with tempfile.TemporaryDirectory(prefix="rollback-", dir=events) as temporary:
                release = Path(temporary) / "release.env"
                host.private_write(release, release_environment(target))
                commands = host.compose(environment, release)
                host.execute(commands + ["config", "--quiet"])
                active = host.running_images(commands, require_running=False)
                for service, reference in active.items():
                    role = "web" if service == "web" else "backend"
                    if reference not in {failed["images"][role], target["images"][role]}:
                        raise ValueError("Active image is outside the reviewed rollback pair")
                already_target = all(
                    value == target["images"]["web" if service == "web" else "backend"]
                    for service, value in active.items()
                )
                # Even target-image containers may have stopped after the failed candidate.
                host.replace_services(commands, target)
                host.smoke_services(commands, origin or host.application_origin(environment))
                actual = query(database, "SELECT version_num FROM migration_meta.alembic_version;")
                if actual != observed:
                    raise ValueError("Database revision changed during rollback")
                host.private_write(current_pointer, release_environment(target))
            return record(
                "restored",
                database_revision_before=observed,
                database_revision_after=actual,
                schema_migrated=False,
                smoke="passed",
                already_target=already_target,
                rollback_seconds=round(monotonic() - start, 3),
            )
    except MaintenanceRequired:
        record("maintenance_required", database_revision=observed, service_replacement=False)
        raise
    except Exception as error:
        record("failed", database_revision=observed, failure_type=type(error).__name__)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--failed-manifest", required=True)
    parser.add_argument("--target-manifest", required=True)
    parser.add_argument("--plan", type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0 or ROOT != Path("/opt/migrationguard"):
        parser.error("Use the cleared platform administrator and protected host checkout")
    os.umask(0o077)
    try:
        if Path("/etc/migrationguard/role").read_text().strip() != "platform":
            raise ValueError("Expected a platform host")
        environment = Path("/etc/migrationguard/environment").read_text().strip()
        plan = json.loads(protected(args.plan).read_text())
        validate_plan(plan, environment, args.failed_manifest, args.target_manifest)
        host = load_host()
        policy = json.loads(protected(host.CONFIG).read_text())
        key = serialization.load_pem_private_key(
            protected(policy["receipt_key"]).read_bytes(), None
        )
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("Expected this host's protected delivery signing key")
        manifests = []
        for sha in (args.failed_manifest, args.target_manifest):
            folder = protected(host.STATE / sha, directory=True)
            manifest = json.loads(protected(folder / "manifest.json").read_text())
            # Root CLI accepts normal GHCR release manifests only, never local QA fixtures.
            validate_manifest(manifest)
            manifests.append(manifest)
        target_receipt = json.loads(
            protected(host.STATE / args.target_manifest / "receipt.json").read_text()
        )
        descriptor = os.open(
            "/run/lock/migrationguard-delivery.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = rollback_verified(
                host,
                manifests[0],
                args.failed_manifest,
                manifests[1],
                args.target_manifest,
                target_receipt,
                key,
                plan,
                {
                    "container": f"mg-{environment}-platform-db-1",
                    "database": "migrationguard",
                    "user": "migrationguard_admin",
                },
                state=host.STATE,
                current_pointer=Path("/etc/migrationguard/current-release.env"),
            )
        print(json.dumps(result))
    except Exception:
        parser.exit(1, "Rollback denied or not confirmed; inspect private rollback evidence\n")


if __name__ == "__main__":
    main()
