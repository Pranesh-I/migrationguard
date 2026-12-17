"""Rollback must fail closed before mutation and retain independently signed decisions."""

import base64
import importlib.util
import json
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

pytest.importorskip("fcntl", reason="Operator rollback is Linux-only")
spec = importlib.util.spec_from_file_location("rollback", Path(__file__).parents[1] / "rollback.py")
rollback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rollback)


@pytest.fixture
def rehearsal(tmp_path, monkeypatch):
    target = {
        "tag": "v0.1.0",
        "commit": "a" * 40,
        "migration_head": "0016_previous",
        "images": {role: role + "@sha256:" + "b" * 64 for role in ("backend", "web")},
    }
    failed = deepcopy(target)
    failed["images"]["web"] = "web@sha256:" + "d" * 64
    plan = {
        "schema_version": 1,
        "environment": "staging",
        "failed_manifest_sha256": "c" * 64,
        "target_manifest_sha256": "a" * 64,
        "expected_database_revision": "0016_previous",
        "decision": "same_revision",
        "reviewed_by": "operator",
        "reviewed_at": "2026-12-17T00:00:00Z",
        "rationale": "Reviewed backward compatibility",
        "backward_compatibility_verified": True,
    }
    key = Ed25519PrivateKey.generate()
    payload = {
        "schema_version": 1,
        "environment": "staging",
        "manifest_sha256": "a" * 64,
        "tag": target["tag"],
        "commit": target["commit"],
        "images": target["images"],
        "migration_revision": target["migration_head"],
        "smoke": "passed",
    }
    receipt = {
        "payload": payload,
        "signature": base64.b64encode(key.sign(rollback.canonical(payload))).decode(),
    }
    calls = []
    host = SimpleNamespace(
        ensure_images=lambda *a, **k: calls.append("inspect"),
        private_write=lambda path, data: path.write_bytes(data),
        compose=lambda *a: ["compose"],
        execute=lambda *a: None,
        running_images=lambda *a, **k: {
            service: failed["images"]["web" if service == "web" else "backend"]
            for service in ("api", "worker", "dispatcher", "web")
        },
        replace_services=lambda *a: calls.append("replace"),
        smoke_services=lambda *a: calls.append("smoke"),
        application_origin=lambda *a: "https://staging.test",
    )

    @contextmanager
    def snapshot(config):
        calls.append("lock")
        try:
            yield {"revision": plan["expected_database_revision"]}
        finally:
            calls.append("unlock")

    monkeypatch.setattr(rollback, "snapshot", snapshot)
    monkeypatch.setattr(rollback, "query", lambda *a: plan["expected_database_revision"])
    tmp_path.chmod(0o700)
    pointer = tmp_path / "current.env"
    pointer.write_bytes(b"previous pointer")

    def run():
        return rollback.rollback_verified(
            host,
            failed,
            "c" * 64,
            target,
            "a" * 64,
            receipt,
            key,
            plan,
            {},
            state=tmp_path,
            current_pointer=pointer,
        )

    return SimpleNamespace(**locals())


@pytest.mark.parametrize(
    "decision,revision",
    [("same_revision", "0016_previous"), ("additive_compatible", "0017_additive")],
)
def test_success_preserves_schema_and_signed_evidence(rehearsal, decision, revision):
    r = rehearsal
    r.plan.update(decision=decision, expected_database_revision=revision)
    r.failed["migration_head"] = revision
    result = r.run()
    assert r.calls == ["lock", "inspect", "replace", "smoke", "unlock"]
    payload = result["payload"]
    assert payload["database_revision_before"] == payload["database_revision_after"] == revision
    assert payload["schema_migrated"] is False
    assert r.pointer.read_bytes() == rollback.release_environment(r.target)
    for path in (r.tmp_path / "rollback-events").glob("*-*.json"):
        if path.name.startswith("plan-"):
            continue
        event = json.loads(path.read_text())
        r.key.public_key().verify(
            base64.b64decode(event["signature"]), rollback.canonical(event["payload"])
        )


@pytest.mark.parametrize(
    "damage", ["maintenance", "unreviewed", "wrong_revision", "wrong_additive"]
)
def test_incompatible_decisions_never_replace_services(rehearsal, damage):
    r = rehearsal
    if damage == "maintenance":
        r.plan["decision"] = "maintenance_restore_required"
    elif damage == "unreviewed":
        r.plan["backward_compatibility_verified"] = False
    elif damage == "wrong_revision":
        r.plan["expected_database_revision"] = "0017_changed"
    else:
        r.plan["decision"] = "additive_compatible"
    with pytest.raises(rollback.MaintenanceRequired):
        r.run()
    assert r.calls == ["lock", "unlock"]
    assert r.pointer.read_bytes() == b"previous pointer"
    assert list((r.tmp_path / "rollback-events").glob("*-maintenance_required.json"))


@pytest.mark.parametrize(
    "field",
    [
        "environment",
        "manifest_sha256",
        "tag",
        "commit",
        "images",
        "migration_revision",
        "smoke",
        "signature",
    ],
)
def test_signed_target_identity_is_bound_before_mutation(rehearsal, field):
    r = rehearsal
    if field == "signature":
        r.receipt["signature"] = base64.b64encode(b"0" * 64).decode()
    else:
        r.receipt["payload"][field] = "wrong"
        r.receipt["signature"] = base64.b64encode(
            r.key.sign(rollback.canonical(r.receipt["payload"]))
        ).decode()
    with pytest.raises((ValueError, InvalidSignature)):
        r.run()
    assert r.calls == []
    assert r.pointer.read_bytes() == b"previous pointer"


@pytest.mark.parametrize("failure", ["unknown_image", "smoke", "schema_changed"])
def test_partial_failure_never_records_success_or_advances_pointer(rehearsal, monkeypatch, failure):
    r = rehearsal
    if failure == "unknown_image":
        r.host.running_images = lambda *a, **k: {"web": "unknown@sha256:" + "f" * 64}
    elif failure == "smoke":

        def fail(*args):
            raise RuntimeError("Smoke failed")

        r.host.smoke_services = fail
    else:
        monkeypatch.setattr(rollback, "query", lambda *a: "0018_unreviewed")
    with pytest.raises((ValueError, RuntimeError)):
        r.run()
    assert r.pointer.read_bytes() == b"previous pointer"
    assert not list((r.tmp_path / "rollback-events").glob("*-restored.json"))
    assert list((r.tmp_path / "rollback-events").glob("*-failed.json"))
    if failure == "unknown_image":
        assert "replace" not in r.calls


@pytest.mark.parametrize(
    "field,value",
    [
        ("environment", "production"),
        ("failed_manifest_sha256", "x"),
        ("expected_database_revision", "head;drop"),
        ("reviewed_at", "2026-12-17"),
        ("rationale", ""),
        ("backward_compatibility_verified", "true"),
    ],
)
def test_plan_validation_binds_scope(rehearsal, field, value):
    plan = dict(rehearsal.plan, **{field: value})
    with pytest.raises(ValueError):
        rollback.validate_plan(plan, "staging", "c" * 64, "a" * 64)


def test_installed_manifest_validator_rejects_local_rehearsal_inputs(rehearsal):
    with pytest.raises(ValueError):
        rollback.validate_manifest({**rehearsal.target, "verification_only": True})
