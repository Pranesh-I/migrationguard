"""Release admission, artifact identity and immutable manifest regressions."""

import importlib.util
import json
from copy import deepcopy
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "release", Path(__file__).resolve().parents[2] / "scripts/release.py",
)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
pytestmark = pytest.mark.unit
REPOSITORY = "Pranesh-I/migrationguard"
COMMIT = "a" * 40
VERSION = "v0.1.0-rc.1"
CI = {"id": 123, "run_attempt": 2, "head_sha": COMMIT, "head_branch": "main",
      "event": "push", "status": "completed", "conclusion": "success",
      "path": ".github/workflows/ci.yml", "head_repository": {"full_name": REPOSITORY},
      "html_url": f"https://github.com/{REPOSITORY}/actions/runs/123"}
JOBS = [{"name": name, "status": "completed", "conclusion": "success"}
        for name in sorted(release.CHECKS)]
EVIDENCE = {"repository": REPOSITORY, "tag": VERSION, "commit": COMMIT,
            "main_commit": COMMIT, "ci": release.validate_ci(CI, JOBS, REPOSITORY, COMMIT)}


@pytest.mark.parametrize("tag", ["v1.2.3", "v0.1.0-rc.1", "v10.20.30-rc.12"])
def test_supported_version_tags(tag):
    release.identity(REPOSITORY, tag, COMMIT)


@pytest.mark.parametrize("tag", ["latest", "v01.2.3", "v1.2", "v1.2.3-rc.0", "v1.2.3;echo x"])
def test_invalid_or_shell_like_tags_are_rejected(tag):
    with pytest.raises(ValueError):
        release.identity(REPOSITORY, tag, COMMIT)


@pytest.mark.parametrize("damage", [
    {"head_sha": "b" * 40}, {"head_branch": "feature"}, {"event": "pull_request"},
    {"status": "in_progress"}, {"conclusion": "failure"}, {"conclusion": "cancelled"},
    {"path": ".github/workflows/other.yml"}, {"head_repository": {"full_name": "fork/repo"}},
    {"head_repository": None},
])
def test_ci_must_be_same_repository_main_push_for_exact_commit(damage):
    with pytest.raises(ValueError):
        release.validate_ci(CI | damage, JOBS, REPOSITORY, COMMIT)


@pytest.mark.parametrize("damage", ["missing", "skipped", "duplicate", "running"])
def test_all_five_jobs_must_succeed(damage):
    jobs = deepcopy(JOBS)
    if damage == "missing":
        jobs.pop()
    elif damage == "duplicate":
        jobs.append(jobs[0])
    else:
        jobs[0]["conclusion" if damage == "skipped" else "status"] = damage
    with pytest.raises(ValueError):
        release.validate_ci(CI, jobs, REPOSITORY, COMMIT)


def mock_gate(monkeypatch, runs=None, *, tag_commit=COMMIT, existing_release=None):
    monkeypatch.setattr(release, "output", lambda *args: COMMIT)
    monkeypatch.setattr(release, "remote_commit", lambda *args: tag_commit)
    monkeypatch.setattr(release, "run", lambda *args, **kwargs: None)

    def api(path, **kwargs):
        if "/git/ref/heads/main" in path:
            return {"object": {"sha": COMMIT}}
        if "/workflows/ci.yml/runs" in path:
            return {"workflow_runs": [CI] if runs is None else runs}
        if "/attempts/" in path:
            return {"jobs": JOBS}
        if "/releases/tags/" in path:
            return existing_release
        raise AssertionError("Unexpected GitHub API request")

    monkeypatch.setattr(release, "api", api)


def test_gate_requires_latest_ci_and_refuses_existing_release(monkeypatch):
    mock_gate(monkeypatch)
    assert release.gate(REPOSITORY, VERSION, COMMIT)["ci"]["run_id"] == 123
    mock_gate(monkeypatch, runs=[CI, CI | {"id": 124, "conclusion": "failure"}])
    with pytest.raises(ValueError, match="latest"):
        release.gate(REPOSITORY, VERSION, COMMIT)
    mock_gate(monkeypatch, existing_release={"id": 999})
    with pytest.raises(ValueError, match="already exists"):
        release.gate(REPOSITORY, VERSION, COMMIT)


def test_gate_rejects_moved_tag_and_commit_outside_main(monkeypatch):
    mock_gate(monkeypatch, tag_commit="b" * 40)
    with pytest.raises(ValueError, match="match"):
        release.gate(REPOSITORY, VERSION, COMMIT)
    mock_gate(monkeypatch)

    def not_ancestor(*args, **kwargs):
        raise release.subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(release, "run", not_ancestor)
    with pytest.raises(release.subprocess.CalledProcessError):
        release.gate(REPOSITORY, VERSION, COMMIT)


def test_lightweight_and_annotated_tag_resolution_is_bounded(monkeypatch):
    monkeypatch.setattr(release, "api", lambda path: {"object": {"type": "commit", "sha": COMMIT}})
    assert release.remote_commit(REPOSITORY, VERSION) == COMMIT
    calls = []

    def annotated(path):
        calls.append(path)
        return {"object": {"type": "tag" if len(calls) == 1 else "commit", "sha": COMMIT}}

    monkeypatch.setattr(release, "api", annotated)
    assert release.remote_commit(REPOSITORY, VERSION) == COMMIT and len(calls) == 2
    monkeypatch.setattr(release, "api", lambda path: {"object": {"type": "tag", "sha": COMMIT}})
    with pytest.raises(ValueError, match="bounded"):
        release.remote_commit(REPOSITORY, VERSION)


@pytest.fixture
def artifact(tmp_path):
    record = {"schema_version": 1, "gate": EVIDENCE, "run_id": 42, "attempt": 1,
              "platform": "linux/amd64", "migration_head": release.migration_head(release.ROOT),
              "images": {}}
    for role in release.ROLES:
        path = tmp_path / f"{role}.tar"
        path.write_bytes(b"archive fixture")
        record["images"][role] = {"archive": path.name, "archive_sha256": release.sha256(path),
                                  "image_id": "sha256:" + "c" * 64}
    return record, tmp_path


@pytest.mark.parametrize("damage", ["commit", "tag", "run", "attempt", "checksum", "path"])
def test_publisher_rejects_foreign_or_changed_artifacts(artifact, damage):
    record, folder = artifact
    release.validate_build(record, folder, EVIDENCE, 42, 1)
    if damage in {"commit", "tag"}:
        record["gate"] = record["gate"] | {damage: "different"}
    elif damage in {"run", "attempt"}:
        record["run_id" if damage == "run" else "attempt"] += 1
    elif damage == "path":
        record["images"]["backend"]["archive"] = "../elsewhere.tar"
    else:
        (folder / "backend.tar").write_bytes(b"tampered")
    with pytest.raises(ValueError):
        release.validate_build(record, folder, EVIDENCE, 42, 1)


def test_manifest_contains_exactly_two_expected_digest_references(artifact):
    record, _ = artifact
    images = {role: f"ghcr.io/{REPOSITORY.lower()}/{role}@sha256:" + "d" * 64
              for role in release.ROLES}
    result = release.manifest(EVIDENCE, record, images)
    assert result["commit"] == COMMIT and result["images"] == images
    assert result["migration_head"] == "0016_github_check_outbox"
    for invalid in (images | {"guest": images["web"]}, images | {"web": "web:latest"},
                    images | {"backend": images["backend"].replace("ghcr.io", "elsewhere.test")}):
        with pytest.raises(ValueError):
            release.manifest(EVIDENCE, record, invalid)


def test_build_metadata_is_accepted_by_the_publisher_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "output", lambda *args: COMMIT)

    def docker(*args, **kwargs):
        if args[:2] == ("docker", "build"):
            Path(args[args.index("--iidfile") + 1]).write_text("sha256:" + "c" * 64)
        elif args[:3] == ("docker", "image", "save"):
            Path(args[args.index("--output") + 1]).write_bytes(b"archive fixture")
        else:
            raise AssertionError("Unexpected build operation")

    monkeypatch.setattr(release, "run", docker)
    folder = tmp_path / "artifacts"
    record = release.build(EVIDENCE, folder, 42, 1)
    saved = json.loads((folder / "build.json").read_text())
    assert saved == record
    release.validate_build(saved, folder, EVIDENCE, 42, 1)


def test_corrupt_archives_are_rejected_before_any_docker_operation(artifact, monkeypatch):
    record, folder = artifact
    commands = []
    original = release.run

    def command(*args, **kwargs):
        commands.append(args)
        if args[:3] == ("docker", "image", "load"):
            return None
        return original(*args, **kwargs)

    # A corrupt archive must be rejected before even loading an image.
    (folder / "build.json").write_text(json.dumps(record))
    (folder / "web.tar").write_bytes(b"tampered")
    monkeypatch.setattr(release, "run", command)
    with pytest.raises(ValueError):
        release.publish(EVIDENCE, folder, 42, 1)
    assert not commands


def test_migration_graph_rejects_disconnected_cycles(tmp_path):
    versions = tmp_path / "backend/alembic/versions"
    versions.mkdir(parents=True)
    for name, parent in (("root", None), ("a", "b"), ("b", "a")):
        (versions / f"{name}.py").write_text(f"revision = {name!r}\ndown_revision = {parent!r}\n")
    with pytest.raises(ValueError, match="cycle"):
        release.migration_head(tmp_path)


def test_child_processes_do_not_receive_github_credentials(monkeypatch):
    captured = {}
    monkeypatch.setenv("GH_TOKEN", "fixture-credential")
    monkeypatch.setenv("GITHUB_TOKEN", "fixture-credential")
    monkeypatch.setattr(release.subprocess, "run", lambda *args, **kwargs: captured.update(kwargs))
    release.run("docker", "version")
    assert "GH_TOKEN" not in captured["env"] and "GITHUB_TOKEN" not in captured["env"]
