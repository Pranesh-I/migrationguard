"""Resolve a GitHub PR to a bounded, immutable SQL bundle."""

import re
from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import dataclass
from hashlib import sha1
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.core.errors import ApiError
from app.db.models import Environment, GitHubBinding
from app.db.models.migration import MAX_MIGRATION_FILES
from app.domain.migrations import prepare_files, sql_path_bytes
from app.integrations.github.bindings import GitHubId
from app.integrations.github.client import GitHubClient, GitHubResponseTooLarge, InstallationToken

_MAX_CHANGED_FILES = 3000
_PAGE_SIZE = 100
_MAX_METADATA = 8 * 1024 * 1024
_VERSION = re.compile(r"([0-9]+)[_-][A-Za-z0-9][A-Za-z0-9_.-]*\.sql", re.IGNORECASE)
Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


class PRRevision(BaseModel):
    model_config = ConfigDict(frozen=True)

    installation_id: GitHubId
    repository_id: GitHubId
    number: GitHubId
    head_sha: Sha
    base_sha: Sha
    base_branch: str


class _Repository(BaseModel):
    id: GitHubId


class _CommitRef(BaseModel):
    sha: Sha


class _PRRef(_CommitRef):
    ref: str
    repo: _Repository | None


class _PullRequest(BaseModel):
    number: GitHubId
    state: str
    head: _PRRef
    base: _PRRef
    changed_files: int = Field(ge=0, strict=True)


class _ChangedFile(BaseModel):
    filename: str
    status: str
    sha: Sha | None = None
    previous_filename: str | None = None


class _GitRef(BaseModel):
    ref: str
    object: _CommitRef


class _Commit(_CommitRef):
    tree: _CommitRef


class _Comparison(BaseModel):
    base_commit: _CommitRef
    merge_base_commit: _CommitRef


class _TreeEntry(_CommitRef):
    path: str
    mode: str
    type: str
    size: int | None = Field(default=None, ge=0)


class _Tree(_CommitRef):
    truncated: bool
    tree: list[_TreeEntry]


class _Blob(_CommitRef):
    size: int = Field(ge=0, strict=True)
    encoding: str
    content: str


_CHANGED_PAGE = TypeAdapter(list[_ChangedFile])


@dataclass(frozen=True, slots=True)
class PRSQLFile:
    path: str
    sql: str
    blob_sha: str
    sha256: str


@dataclass(frozen=True, slots=True)
class PRSQLInputs:
    revision: PRRevision
    baseline_snapshot_id: UUID
    status: Literal["ready", "review", "no_sql"]
    files: tuple[PRSQLFile, ...] = ()
    bundle_sha256: str | None = None
    reason: str | None = None
    skipped_files: int = 0


class _Review(Exception):
    """Return a stable review reason without exposing a partial bundle."""


class _Reader:
    def __init__(self, client: GitHubClient, token: InstallationToken, repository: str) -> None:
        self.client = client
        self.token = token
        self.root = f"/repos/{repository}"

    def get(self, path: str, *, limit: int = _MAX_METADATA) -> bytes:
        return self.client.get(self.token, self.root + path, max_bytes=limit)

    def pull_request(self, revision: PRRevision) -> _PullRequest:
        pr = _PullRequest.model_validate_json(self.get(f"/pulls/{revision.number}"))
        if pr.head.repo is None or pr.base.repo is None:
            raise _Review("missing_pr_repository")
        if pr.base.repo.id != revision.repository_id or pr.base.ref != revision.base_branch:
            raise _Review("base_mapping_mismatch")
        if pr.head.repo.id != revision.repository_id:
            raise _Review("fork_pull_request")
        if (pr.number, pr.state, pr.head.sha, pr.base.sha) != (
            revision.number, "open", revision.head_sha, revision.base_sha,
        ):
            raise _Review("pr_revision_changed")
        ref_path = quote(revision.base_branch, safe="/")
        tip = _GitRef.model_validate_json(self.get(f"/git/ref/heads/{ref_path}"))
        if tip.ref != f"refs/heads/{revision.base_branch}" or tip.object.sha != revision.base_sha:
            raise _Review("pr_revision_changed")
        return pr

    def changed_files(self, pr: _PullRequest) -> list[_ChangedFile]:
        if pr.changed_files > _MAX_CHANGED_FILES:
            raise _Review("changed_file_limit")
        files: list[_ChangedFile] = []
        for offset in range(0, pr.changed_files, _PAGE_SIZE):
            page = offset // _PAGE_SIZE + 1
            batch = _CHANGED_PAGE.validate_json(self.get(
                f"/pulls/{pr.number}/files?per_page={_PAGE_SIZE}&page={page}",
            ))
            if len(batch) != min(_PAGE_SIZE, pr.changed_files - offset):
                raise _Review("incomplete_changed_files")
            files.extend(batch)
        if len({item.filename for item in files}) != len(files):
            raise _Review("incomplete_changed_files")
        return files

    def merge_base(self, revision: PRRevision) -> str:
        comparison = _Comparison.model_validate_json(self.get(
            f"/compare/{revision.base_sha}...{revision.head_sha}?per_page=1",
        ))
        if comparison.base_commit.sha != revision.base_sha:
            raise _Review("base_mapping_mismatch")
        return comparison.merge_base_commit.sha

    def tree(self, commit_sha: str) -> dict[str, _TreeEntry]:
        commit = _Commit.model_validate_json(self.get(f"/git/commits/{commit_sha}"))
        if commit.sha != commit_sha:
            raise _Review("head_object_mismatch")
        tree = _Tree.model_validate_json(self.get(f"/git/trees/{commit.tree.sha}?recursive=1"))
        if tree.truncated:
            raise _Review("incomplete_head_tree")
        entries = {item.path: item for item in tree.tree}
        if tree.sha != commit.tree.sha or len(entries) != len(tree.tree):
            raise _Review("head_object_mismatch")
        return entries

    def sql_blob(self, entry: _TreeEntry, remaining: int) -> tuple[str, int]:
        if entry.type != "blob" or entry.mode not in {"100644", "100755"}:
            raise _Review("unsupported_sql_object")
        if entry.size is None:
            raise _Review("invalid_sql_blob")
        if entry.size > remaining:
            raise _Review("sql_byte_limit")
        blob = _Blob.model_validate_json(self.get(
            f"/git/blobs/{entry.sha}", limit=2 * entry.size + 4096,
        ))
        if blob.sha != entry.sha or blob.size != entry.size or blob.encoding != "base64":
            raise _Review("invalid_sql_blob")
        try:
            raw = b64decode(blob.content.replace("\r", "").replace("\n", ""), validate=True)
            sql = raw.decode("utf-8")
        except (Base64Error, UnicodeError, ValueError):
            raise _Review("invalid_sql_blob") from None
        git_header = f"blob {len(raw)}\0".encode("ascii")
        digest = sha1(git_header + raw, usedforsecurity=False).hexdigest()
        if len(raw) != entry.size or digest != entry.sha:
            raise _Review("head_object_mismatch")
        if sql.startswith("version https://git-lfs.github.com/spec/v1"):
            raise _Review("unsupported_sql_object")
        return sql, len(raw)


def _in_scope(path: str, directory: str) -> bool:
    return path.startswith(directory + "/") and path.lower().endswith(".sql")


def _select(files: list[_ChangedFile], directory: str) -> tuple[list[_ChangedFile], int]:
    selected: dict[int, _ChangedFile] = {}
    for file in files:
        if file.previous_filename and _in_scope(file.previous_filename, directory):
            raise _Review("removed_or_renamed_sql")
        if not _in_scope(file.filename, directory):
            continue
        if file.status in {"removed", "renamed"}:
            raise _Review("removed_or_renamed_sql")
        if file.status not in {"added", "modified"}:
            raise _Review("unsupported_sql_change")
        sql_path_bytes(file.filename)
        match = _VERSION.fullmatch(file.filename.rsplit("/", 1)[-1])
        if match is None:
            raise _Review("invalid_sql_version")
        version = int(match[1])
        if version in selected:
            raise _Review("duplicate_sql_version")
        selected[version] = file
        if len(selected) > MAX_MIGRATION_FILES:
            raise _Review("sql_file_limit")
    return [selected[version] for version in sorted(selected)], len(files) - len(selected)


def _sql_entries(tree: dict[str, _TreeEntry], directory: str) -> dict[str, tuple[str, str]]:
    return {
        path: (entry.sha, entry.mode)
        for path, entry in tree.items()
        if entry.type != "tree" and _in_scope(path, directory)
    }


def _resolve(
    reader: _Reader, revision: PRRevision, baseline_id: UUID, directory: str, max_sql_bytes: int,
) -> PRSQLInputs:
    pr = reader.pull_request(revision)
    selected, skipped = _select(reader.changed_files(pr), directory)
    merge_base = reader.merge_base(revision)
    tree = reader.tree(revision.head_sha)
    before = _sql_entries(reader.tree(merge_base), directory)
    after = _sql_entries(tree, directory)
    if before.keys() - after.keys():
        raise _Review("removed_or_renamed_sql")
    if any(item.filename not in after for item in selected):
        raise _Review("missing_sql_path")
    expected = {path for path in after if before.get(path) != after[path]}
    if expected != {item.filename for item in selected}:
        raise _Review("changed_sql_mismatch")
    if not selected:
        if reader.pull_request(revision).changed_files != pr.changed_files:
            raise _Review("pr_revision_changed")
        return PRSQLInputs(revision, baseline_id, "no_sql", skipped_files=skipped)
    sources: list[tuple[str, str]] = []
    remaining = max_sql_bytes
    for item in selected:
        entry = tree[item.filename]
        if item.sha != entry.sha:
            raise _Review("head_object_mismatch")
        sql, size = reader.sql_blob(entry, remaining)
        remaining -= size
        sources.append((item.filename, sql))
    if reader.pull_request(revision).changed_files != pr.changed_files:
        raise _Review("pr_revision_changed")
    digest, rows = prepare_files(sources, max_sql_bytes)
    files = tuple(
        PRSQLFile(row.path, row.sql_text, tree[row.path].sha, row.sha256) for row in rows
    )
    return PRSQLInputs(revision, baseline_id, "ready", files, digest, skipped_files=skipped)


def resolve_pr_inputs(
    client: GitHubClient, binding: GitHubBinding, environment: Environment, revision: PRRevision,
    *, max_sql_bytes: int,
) -> PRSQLInputs:
    """Return pinned SQL, no in-scope edits, or a review reason. Transient API errors propagate."""
    baseline = binding.baseline_snapshot_id
    if (
        (binding.org_id, binding.project_id, binding.environment_id)
        != (environment.org_id, environment.project_id, environment.id)
        or baseline != environment.baseline_snapshot_id
        or (binding.installation_id, binding.repository_id, binding.base_branch)
        != (revision.installation_id, revision.repository_id, revision.base_branch)
        or environment.archived_at is not None
    ):
        return PRSQLInputs(revision, baseline, "review", reason="base_mapping_mismatch")
    token = None
    try:
        token = client.issue_token(
            binding.installation_id, binding.repository_id,
            permissions={"contents": "read", "pull_requests": "read"},
        )
        repository = client.repository(token, binding.repository_id)
        return _resolve(
            _Reader(client, token, repository.full_name), revision, baseline,
            binding.sql_directory, max_sql_bytes,
        )
    except _Review as error:
        reason = str(error)
    except ValidationError:
        reason = "invalid_github_metadata"
    except GitHubResponseTooLarge:
        reason = "github_response_limit"
    except ApiError as error:
        if error.status_code not in {404, 413, 422}:
            raise
        reason = "missing_github_input" if error.status_code == 404 else error.code
    finally:
        if token is not None:
            client.revoke_token(token)
    return PRSQLInputs(revision, baseline, "review", reason=reason)
