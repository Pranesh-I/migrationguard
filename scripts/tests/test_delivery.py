"""Delivery provenance, transport isolation and broker admission regressions."""

import importlib.util
import json
import sys
from copy import deepcopy
from pathlib import Path
from urllib.error import HTTPError

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import delivery  # noqa: E402

pytestmark = pytest.mark.unit
REPO = "Pranesh-I/migrationguard"
SHA = "a" * 40
CI = {
    "run_id": 1,
    "attempt": 1,
    "url": f"https://github.com/{REPO}/actions/runs/1",
    "checks": sorted(delivery.CHECKS),
}
MANIFEST = {
    "schema_version": 1,
    "repository": REPO,
    "tag": "v0.1.0-rc.1",
    "commit": SHA,
    "ci": CI,
    "build_run_id": 2,
    "build_attempt": 1,
    "platform": "linux/amd64",
    "migration_head": "0016_github_check_outbox",
    "created_at": "2026-12-17T00:00:00Z",
    "images": {
        role: f"ghcr.io/{REPO.lower()}/{role}@sha256:" + "b" * 64 for role in ("backend", "web")
    },
}


@pytest.mark.parametrize(
    "field,value",
    [
        ("repository", "fork/repo"),
        ("tag", "latest"),
        ("commit", "main"),
        ("platform", "linux/arm64"),
        ("build_run_id", True),
        ("build_attempt", 0),
        ("migration_head", "revision;command"),
        ("created_at", "2026-12-17T00:00:00"),
    ],
)
def test_manifest_rejects_wrong_or_mutable_identity(field, value):
    with pytest.raises(ValueError):
        delivery.validate_manifest(MANIFEST | {field: value})


def test_manifest_rejects_missing_role_wrong_namespace_and_mutable_tag():
    assert delivery.validate_manifest(MANIFEST) == MANIFEST
    for images in (
        {"web": MANIFEST["images"]["web"]},
        MANIFEST["images"] | {"web": "ghcr.io/pranesh-i/migrationguard/web:latest"},
        MANIFEST["images"]
        | {"web": MANIFEST["images"]["web"].replace("ghcr.io", "elsewhere.test")},
    ):
        with pytest.raises(ValueError):
            delivery.validate_manifest(MANIFEST | {"images": images})


@pytest.mark.parametrize(
    "environment,reviews,allowed",
    [
        ("staging", [], True),
        ("production", [], False),
        (
            "production",
            [
                {
                    "state": "approved",
                    "user": {"login": "Pranesh-I"},
                    "environments": [{"name": "production"}],
                }
            ],
            True,
        ),
        (
            "production",
            [
                {
                    "state": "approved",
                    "user": {"login": "other"},
                    "environments": [{"name": "production"}],
                }
            ],
            False,
        ),
    ],
)
def test_production_requires_actual_recorded_review(environment, reviews, allowed):
    class Client:
        def read(self, path):
            if path.endswith("approvals"):
                return reviews
            if "/compare/" in path:
                return {"merge_base_commit": {"sha": SHA}}
            if "/jobs?" in path:
                return {"jobs": [{"name": f"deliver-{environment}", "status": "in_progress"}]}
            return {
                "path": ".github/workflows/deploy.yml",
                "head_repository": {"full_name": REPO},
                "head_sha": SHA,
                "head_branch": "main",
                "status": "in_progress",
                "event": "workflow_run" if environment == "staging" else "workflow_dispatch",
            }

    if allowed:
        delivery.verify_delivery_job(Client(), 3, 1, environment)
    else:
        with pytest.raises(ValueError, match="approval"):
            delivery.verify_delivery_job(Client(), 3, 1, environment)


@pytest.mark.parametrize(
    "path,accept,location",
    [
        ("/repos/owner/repo/releases/assets/1", "application/octet-stream",
         "https://release-assets.githubusercontent.com/fixture"),
        ("/repos/owner/repo/actions/artifacts/1/zip", "application/vnd.github+json",
         "https://fixture.blob.core.windows.net/receipt.zip"),
    ],
)
def test_asset_redirect_drops_authorization(monkeypatch, path, accept, location):
    requests = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return b"fixture"

    class Opener:
        def open(self, request, **kwargs):
            requests.append(request)
            if len(requests) == 1:
                raise HTTPError(
                    request.full_url,
                    302,
                    "redirect",
                    {"Location": location},
                    None,
                )
            return Response()

    monkeypatch.setattr(delivery, "build_opener", lambda *args: Opener())
    assert delivery.GitHub("fixture-token").read(path, binary=True) == b"fixture"
    assert requests[0].get_header("Authorization") == "Bearer fixture-token"
    assert requests[0].get_header("Accept") == accept
    assert requests[1].get_header("Authorization") is None


def test_asset_redirect_rejects_untrusted_host(monkeypatch):
    class Opener:
        def open(self, request, **kwargs):
            raise HTTPError(
                request.full_url,
                302,
                "redirect",
                {"Location": "https://untrusted.test/asset"},
                None,
            )

    monkeypatch.setattr(delivery, "build_opener", lambda *args: Opener())
    with pytest.raises(ValueError, match="unavailable"):
        delivery.GitHub("fixture-token").read("/fixture", binary=True)


def test_release_requires_asset_integrity_before_provenance_requests():
    class Client:
        def read(self, path, **kwargs):
            if "/releases/tags/" in path:
                return {
                    "draft": False,
                    "tag_name": MANIFEST["tag"],
                    "assets": [
                        {
                            "id": 1,
                            "name": "deployment-manifest.json",
                            "size": 10,
                            "digest": "sha256:" + "0" * 64,
                        }
                    ],
                }
            if "/releases/assets/" in path:
                return json.dumps(MANIFEST).encode()
            raise AssertionError("Unverified release must not request more provenance")

    with pytest.raises(ValueError, match="bytes changed"):
        delivery.verify_release(Client(), MANIFEST["tag"])


def test_broker_ignores_untrusted_workflow_and_non_main_runs(monkeypatch):
    spec = importlib.util.spec_from_file_location("broker", SCRIPTS / "delivery-broker.py")
    broker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(broker)
    records = [
        {"path": ".github/workflows/other.yml", "head_branch": "main"},
        {"path": ".github/workflows/deploy.yml", "head_branch": "feature"},
    ]
    monkeypatch.setattr(broker, "gh", lambda *args, **kwargs: {"workflow_runs": deepcopy(records)})
    assert broker.queued() is None


def test_broker_rejects_vm_outside_owned_workspace(tmp_path):
    spec = importlib.util.spec_from_file_location("broker", SCRIPTS / "delivery-broker.py")
    broker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(broker)
    with pytest.raises(ValueError, match="outside"):
        broker.vm(
            {"workspace": str(tmp_path / "owned"), "vmx": str(tmp_path / "other.vmx")}, "stop"
        )


@pytest.mark.parametrize(
    "damage", [None, "ci_failed", "tag_moved", "outside_main", "build_failed", "foreign_build"]
)
def test_release_verifies_the_entire_immutable_provenance_chain(damage):
    raw = json.dumps(MANIFEST).encode()
    ci_run = {
        "id": 1,
        "run_attempt": 1,
        "html_url": CI["url"],
        "head_sha": SHA,
        "head_branch": "main",
        "event": "push",
        "status": "completed",
        "conclusion": "failure" if damage == "ci_failed" else "success",
        "path": ".github/workflows/ci.yml",
        "head_repository": {"full_name": REPO},
    }
    build = ci_run | {
        "id": 2,
        "path": ".github/workflows/release.yml",
        "conclusion": "failure" if damage == "build_failed" else "success",
        "head_repository": {"full_name": "fork/repo" if damage == "foreign_build" else REPO},
    }
    prefix = f"/repos/{REPO}"
    records = {
        prefix + "/releases/tags/" + MANIFEST["tag"]: {
            "draft": False,
            "tag_name": MANIFEST["tag"],
            "assets": [
                {
                    "id": 9,
                    "name": "deployment-manifest.json",
                    "size": len(raw),
                    "digest": "sha256:" + delivery.digest(raw),
                }
            ],
        },
        prefix + "/releases/assets/9": raw,
        prefix + "/git/ref/tags/" + MANIFEST["tag"]: {
            "object": {"type": "commit", "sha": "d" * 40 if damage == "tag_moved" else SHA},
        },
        prefix + f"/compare/{SHA}...main": {
            "merge_base_commit": {"sha": "e" * 40 if damage == "outside_main" else SHA},
        },
        prefix + "/actions/runs/1/attempts/1": ci_run,
        prefix + "/actions/runs/1/attempts/1/jobs?per_page=100": {
            "jobs": [
                {"name": name, "status": "completed", "conclusion": "success"}
                for name in delivery.CHECKS
            ],
        },
        prefix + "/actions/runs/2/attempts/1": build,
    }

    class Client:
        def read(self, path, **kwargs):
            return records[path]

    if damage:
        with pytest.raises(ValueError):
            delivery.verify_release(Client(), MANIFEST["tag"])
    else:
        assert delivery.verify_release(Client(), MANIFEST["tag"]) == (
            MANIFEST,
            delivery.digest(raw),
        )
