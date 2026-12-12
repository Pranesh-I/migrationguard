"""Repository-scoped GitHub requests used by the scheduling loop."""

from contextlib import contextmanager
from urllib.parse import urlencode
from uuid import UUID

from pydantic import BaseModel, TypeAdapter, ValidationError

from app.core.errors import ApiError
from app.integrations.github.client import GitHubClient, GitHubResponseTooLarge, InstallationToken
from app.integrations.github.pr_inputs import PRRevision, Sha

CHECK_NAME = "MigrationGuard / compatibility"
PAGE_SIZE = 20
_METADATA_LIMIT = 4 * 1024 * 1024


class _Identity(BaseModel):
    id: int


class _Ref(BaseModel):
    sha: Sha
    ref: str
    repo: _Identity | None


class Pull(BaseModel):
    number: int
    state: str
    head: _Ref
    base: _Ref

    def revision(self, installation: int, repository: int) -> PRRevision:
        return PRRevision(
            installation_id=installation, repository_id=repository, number=self.number,
            base_branch=self.base.ref, head_sha=self.head.sha, base_sha=self.base.sha,
        )


class Check(BaseModel):
    id: int
    name: str
    head_sha: Sha
    external_id: str | None
    app: _Identity | None

    def belongs_to(self, app: int, external_id: UUID, head: str) -> bool:
        return (
            self.app is not None and self.app.id == app and self.name == CHECK_NAME
            and self.external_id == str(external_id) and self.head_sha == head
        )


class _Checks(BaseModel):
    total_count: int
    check_runs: list[Check]


class _Permission(BaseModel):
    permission: str


_PULLS = TypeAdapter(list[Pull])


class Repository:
    def __init__(self, github: GitHubClient, token: InstallationToken, name: str) -> None:
        self.github = github
        self.token = token
        self.root = f"/repos/{name}"

    @staticmethod
    @contextmanager
    def _response():
        try:
            yield
        except (ValidationError, GitHubResponseTooLarge):
            raise ApiError(503, "github_unavailable", "GitHub metadata unavailable") from None

    def _get(self, suffix: str) -> bytes:
        return self.github.get(self.token, self.root + suffix, max_bytes=_METADATA_LIMIT)

    def pull(self, number: int) -> Pull:
        with self._response():
            pull = Pull.model_validate_json(self._get(f"/pulls/{number}"))
            if pull.number != number:
                raise ApiError(503, "github_unavailable", "GitHub pull request did not match")
            return pull

    def open_pulls(self, branch: str, page: int) -> list[Pull]:
        query = urlencode({
            "state": "open", "base": branch, "sort": "created", "direction": "asc",
            "per_page": PAGE_SIZE, "page": page,
        })
        with self._response():
            return _PULLS.validate_json(self._get(f"/pulls?{query}"))

    def check(self, check_id: int) -> Check:
        with self._response():
            check = Check.model_validate_json(self._get(f"/check-runs/{check_id}"))
            if check.id != check_id:
                raise ApiError(503, "github_unavailable", "GitHub check did not match")
            return check

    def may_rerequest(self, login: str) -> bool:
        with self._response():
            permission = _Permission.model_validate_json(self._get(
                f"/collaborators/{login}/permission",
            ))
        return permission.permission in {"write", "maintain", "admin"}

    def no_sql_check(self, run_id: UUID, head: str) -> int:
        query = urlencode({"check_name": CHECK_NAME, "filter": "all", "per_page": 100})
        with self._response():
            for page in range(1, 11):
                checks = _Checks.model_validate_json(self._get(
                    f"/commits/{head}/check-runs?{query}&page={page}",
                ))
                for check in checks.check_runs:
                    if check.belongs_to(self.github.app_id, run_id, head):
                        return check.id
                expected = min(100, max(0, checks.total_count - (page - 1) * 100))
                if len(checks.check_runs) != expected:
                    raise ApiError(503, "github_unavailable", "GitHub check list is incomplete")
                if checks.total_count <= page * 100:
                    break
            else:
                raise ApiError(503, "github_unavailable", "GitHub check list exceeds scan limit")
            item = Check.model_validate_json(self.github.post(
                self.token, self.root + "/check-runs", max_bytes=_METADATA_LIMIT,
                payload={
                    "name": CHECK_NAME, "head_sha": head, "external_id": str(run_id),
                    "status": "completed", "conclusion": "success",
                    "output": {
                        "title": "No in-scope SQL changes",
                        "summary": "The verified pull request changes no configured SQL files.",
                    },
                },
            ))
            if not item.belongs_to(self.github.app_id, run_id, head):
                raise ApiError(503, "github_unavailable", "GitHub check response did not match")
            return item.id


@contextmanager
def open_repository(
    github: GitHubClient, installation: int, repository: int, *, checks: str | None = None,
):
    permissions = {"contents": "read", "pull_requests": "read"}
    if checks is not None:
        permissions["checks"] = checks
    token = github.issue_token(installation, repository, permissions=permissions)
    try:
        name = github.repository(token, repository).full_name
        yield Repository(github, token, name)
    finally:
        github.revoke_token(token)
