import json
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from hashlib import sha1, sha256
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.core.errors import ApiError
from app.db.models import Environment, GitHubBinding
from app.integrations.github.client import GitHubClient
from app.integrations.github.pr_inputs import PRRevision, resolve_pr_inputs

pytestmark = pytest.mark.unit
HEAD = "a" * 40
BASE = "b" * 40
TREE = "c" * 40
BASE_TREE = "d" * 40
ROOT = "/repos/owner/demo"


def blob_sha(raw):
    return sha1(f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest()


class GitHub:
    def __init__(self):
        self.files = []
        self.entries = {}
        self.base_entries = {}
        self.blobs = {}
        self.truncated = False
        self.pr_reads = 0
        self.ref_reads = 0
        self.calls = []
        self.pr_change = {}
        self.branch_tip_moves = False
        self.list_limit = None
        self.head_repo = {"id": 37}
        self.blob_error = None

    def add(self, name, raw=b"SELECT 1;\n", *, status="added", mode="100644"):
        digest = blob_sha(raw)
        self.files.append({"filename": name, "status": status, "sha": digest})
        self.entries[name] = {
            "path": name, "type": "blob", "mode": mode, "size": len(raw), "sha": digest,
        }
        self.blobs[digest] = {
            "sha": digest, "size": len(raw), "encoding": "base64",
            "content": b64encode(raw).decode() + "\n",
        }
        return digest

    def __call__(self, request):
        assert request.url.host == "api.github.com"
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/app/installations/31/access_tokens":
            assert json.loads(request.content) == {
                "repository_ids": [37],
                "permissions": {"contents": "read", "pull_requests": "read"},
            }
            return httpx.Response(201, json={
                "token": "test-installation-token",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            })
        assert request.headers["Authorization"] == "Bearer test-installation-token"
        if path == "/installation/token":
            assert request.method == "DELETE"
            return httpx.Response(204)
        if path == "/installation/repositories":
            return httpx.Response(200, json={
                "total_count": 1, "repositories": [{"id": 37, "full_name": "owner/demo"}],
            })
        if path == ROOT + "/pulls/1":
            self.pr_reads += 1
            payload = {
                "number": 1, "state": "open", "changed_files": len(self.files),
                "head": {"sha": HEAD, "ref": "feature", "repo": self.head_repo},
                "base": {"sha": BASE, "ref": "main", "repo": {"id": 37}},
            }
            if self.pr_reads > 1:
                payload.update(self.pr_change)
            return httpx.Response(200, json=payload)
        if path == ROOT + "/git/ref/heads/main":
            self.ref_reads += 1
            sha = HEAD if self.ref_reads > 1 and self.branch_tip_moves else BASE
            return httpx.Response(200, json={"ref": "refs/heads/main", "object": {"sha": sha}})
        if path == ROOT + "/pulls/1/files":
            assert request.url.params["per_page"] == "100"
            offset = (int(request.url.params["page"]) - 1) * 100
            page = self.files[:self.list_limit][offset:offset + 100]
            return httpx.Response(200, json=page)
        if path == ROOT + f"/git/commits/{HEAD}":
            return httpx.Response(200, json={"sha": HEAD, "tree": {"sha": TREE}})
        if path == ROOT + f"/compare/{BASE}...{HEAD}":
            assert request.url.params["per_page"] == "1"
            return httpx.Response(200, json={
                "base_commit": {"sha": BASE}, "merge_base_commit": {"sha": BASE},
            })
        if path == ROOT + f"/git/commits/{BASE}":
            return httpx.Response(200, json={"sha": BASE, "tree": {"sha": BASE_TREE}})
        if path == ROOT + f"/git/trees/{BASE_TREE}":
            return httpx.Response(200, json={
                "sha": BASE_TREE, "tree": list(self.base_entries.values()), "truncated": False,
            })
        if path == ROOT + f"/git/trees/{TREE}":
            assert request.url.params["recursive"] == "1"
            return httpx.Response(200, json={
                "sha": TREE, "tree": list(self.entries.values()), "truncated": self.truncated,
            })
        if path.startswith(ROOT + "/git/blobs/"):
            if self.blob_error:
                return httpx.Response(self.blob_error)
            return httpx.Response(200, json=self.blobs[path.rsplit("/", 1)[-1]])
        pytest.fail(f"Unexpected GitHub route {path}")


@pytest.fixture
def resolver(monkeypatch):
    monkeypatch.setattr("app.integrations.github.client._app_jwt", lambda *_: "app-jwt")
    org, project, env, snapshot = [uuid4() for _ in range(4)]
    environment = Environment(id=env, org_id=org, project_id=project, baseline_snapshot_id=snapshot)
    binding = GitHubBinding(
        org_id=org, project_id=project, environment_id=env, baseline_snapshot_id=snapshot,
        installation_id=31, repository_id=37, base_branch="main", sql_directory="migrations",
    )
    revision = PRRevision(
        installation_id=31, repository_id=37, number=1, head_sha=HEAD,
        base_sha=BASE, base_branch="main",
    )
    github = GitHub()

    def resolve(**kwargs):
        with httpx.Client(transport=httpx.MockTransport(github)) as http:
            return resolve_pr_inputs(
                GitHubClient(http, 7, Path("unused")), binding, environment, revision, **kwargs,
            )

    return github, binding, environment, resolve


def test_paginates_and_reads_ordered_sql_from_the_verified_head(resolver):
    github, binding, _, resolve = resolver
    later = b"SELECT 10;\n"
    early = "-- résumé\r\nSELECT 2;\r\n".encode()
    github.add("migrations/10-later.sql", later)
    for index in range(99):
        github.add(f"docs/change-{index}.txt")
    sha = github.add("migrations/nested/02-earlier.sql", early)
    resolved = resolve(max_sql_bytes=1000)
    assert resolved.status == "ready" and resolved.reason is None
    assert resolved.baseline_snapshot_id == binding.baseline_snapshot_id
    assert resolved.skipped_files == 99
    assert [item.path for item in resolved.files] == [
        "migrations/nested/02-earlier.sql", "migrations/10-later.sql",
    ]
    assert resolved.files[0].sql.encode() == early
    assert resolved.files[0].blob_sha == sha
    assert resolved.files[0].sha256 == sha256(early).hexdigest()
    assert resolved.bundle_sha256 and github.pr_reads == github.ref_reads == 2
    assert sum(path.endswith("/pulls/1/files") for _, path in github.calls) == 2
    assert sum("/git/blobs/" in path for _, path in github.calls) == 2
    assert github.calls[-1] == ("DELETE", "/installation/token")


@pytest.mark.parametrize("change", ["head", "base", "branch_tip"])
def test_revision_races_discard_already_downloaded_sql(resolver, change):
    github, _, _, resolve = resolver
    github.add("migrations/01-first.sql")
    if change == "branch_tip":
        github.branch_tip_moves = True
    else:
        github.pr_change[change] = {"sha": TREE, "ref": "main", "repo": {"id": 37}}
    result = resolve(max_sql_bytes=1000)
    assert (result.status, result.reason, result.files) == ("review", "pr_revision_changed", ())
    assert any("/git/blobs/" in path for _, path in github.calls)


def test_no_sql_skips_files_outside_the_exact_directory_and_non_sql(resolver):
    github, _, _, resolve = resolver
    github.add("migrations-other/01-change.sql")
    github.add("migrations/README.md")
    result = resolve(max_sql_bytes=1000)
    assert (result.status, result.skipped_files, result.files) == ("no_sql", 2, ())
    assert not any("/git/blobs/" in path for _, path in github.calls)


def test_changed_file_page_cannot_hide_sql_from_the_immutable_diff(resolver):
    github, _, _, resolve = resolver
    github.add("migrations/01-hidden.sql")
    github.files.clear()
    github.add("docs/README.md")
    assert resolve(max_sql_bytes=1000).reason == "changed_sql_mismatch"
    assert not any("/git/blobs/" in path for _, path in github.calls)


@pytest.mark.parametrize(("head", "reason"), [
    ({"id": 83}, "fork_pull_request"), (None, "missing_pr_repository"),
])
def test_fork_or_missing_head_requires_review_before_fetching_any_files(resolver, head, reason):
    github, _, _, resolve = resolver
    github.head_repo = head
    github.add("migrations/01-first.sql")
    assert resolve(max_sql_bytes=1000).reason == reason
    assert not any(path.endswith("/files") for _, path in github.calls)


def test_mismatched_approved_baseline_never_mints_a_token(resolver):
    github, _, environment, resolve = resolver
    environment.baseline_snapshot_id = uuid4()
    assert resolve(max_sql_bytes=1000).reason == "base_mapping_mismatch"
    assert github.calls == []


@pytest.mark.parametrize(("case", "expected"), [
    ("removed", "removed_or_renamed_sql"),
    ("renamed", "removed_or_renamed_sql"),
    ("unsupported_change", "unsupported_sql_change"),
    ("no_version", "invalid_sql_version"),
    ("duplicate_version", "duplicate_sql_version"),
    ("partial_pages", "incomplete_changed_files"),
    ("missing_path", "missing_sql_path"),
    ("truncated_tree", "incomplete_head_tree"),
    ("symlink", "unsupported_sql_object"),
    ("lfs", "unsupported_sql_object"),
    ("missing_blob", "missing_github_input"),
    ("mismatched_listing", "head_object_mismatch"),
    ("tampered_content", "head_object_mismatch"),
    ("invalid_utf8", "invalid_sql_blob"),
    ("byte_limit", "sql_byte_limit"),
])
def test_unverifiable_inputs_do_not_return_partial_sql(resolver, case, expected):
    github, _, _, resolve = resolver
    name = "migrations/01-first.sql"
    raw = b"SELECT 1;\n"
    digest = github.add(name, raw)
    if case == "removed":
        github.files[0]["status"] = "removed"
    elif case == "renamed":
        github.files[0].update(status="renamed", previous_filename=name, filename="old.sql")
    elif case == "unsupported_change":
        github.files[0]["status"] = "changed"
    elif case == "no_version":
        github.files[0]["filename"] = "migrations/no-version.sql"
    elif case == "duplicate_version":
        github.add("migrations/1-duplicate.sql")
    elif case == "partial_pages":
        github.list_limit = 0
    elif case == "missing_path":
        github.entries.pop(name)
    elif case == "truncated_tree":
        github.truncated = True
    elif case == "symlink":
        github.entries[name]["mode"] = "120000"
    elif case in {"lfs", "invalid_utf8"}:
        github.files.clear()
        raw = b"version https://git-lfs.github.com/spec/v1\n" if case == "lfs" else b"\xff"
        github.add(name, raw)
    elif case == "missing_blob":
        github.blob_error = 404
    elif case == "mismatched_listing":
        github.files[0]["sha"] = BASE
    elif case == "tampered_content":
        github.blobs[digest]["content"] = b64encode(b"SELECT 2;\n").decode()
    result = resolve(max_sql_bytes=4 if case == "byte_limit" else 1000)
    assert (result.status, result.reason, result.files) == ("review", expected, ())
    assert result.bundle_sha256 is None


def test_transient_github_errors_remain_retryable(resolver):
    github, _, _, resolve = resolver
    github.add("migrations/01-first.sql")
    github.blob_error = 503
    with pytest.raises(ApiError) as error:
        resolve(max_sql_bytes=1000)
    assert error.value.status_code == 503
    assert github.calls[-1] == ("DELETE", "/installation/token")
