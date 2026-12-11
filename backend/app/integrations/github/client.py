"""Authenticate to GitHub with an app JWT and an installation-scoped token."""

import json
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import AwareDatetime, BaseModel, Field, SecretStr, ValidationError

from app.core.errors import ApiError

GITHUB_API = "https://api.github.com"


class InstallationToken(BaseModel):
    token: SecretStr
    expires_at: AwareDatetime


class Repository(BaseModel):
    id: int
    full_name: str = Field(pattern=r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+$")


class RepositoryList(BaseModel):
    total_count: int
    repositories: list[Repository]


class BranchRef(BaseModel):
    ref: str


def _denied() -> ApiError:
    return ApiError(404, "github_repository_unavailable", "GitHub repository or branch unavailable")


def _unavailable() -> ApiError:
    return ApiError(503, "github_unavailable", "GitHub App verification is unavailable")


def _encode(value: bytes) -> bytes:
    return urlsafe_b64encode(value).rstrip(b"=")


def _app_jwt(app_id: int, key_path: Path, now: datetime) -> str:
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, TypeError, ValueError):
        raise _unavailable() from None
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise _unavailable()
    timestamp = int(now.timestamp())
    claims = json.dumps({"iat": timestamp - 60, "exp": timestamp + 480, "iss": str(app_id)})
    message = _encode(b'{"alg":"RS256","typ":"JWT"}') + b"." + _encode(claims.encode())
    signature = key.sign(message, padding.PKCS1v15(), hashes.SHA256())
    return (message + b"." + _encode(signature)).decode("ascii")


class GitHubClient:
    def __init__(self, http: httpx.Client, app_id: int, key_path: Path) -> None:
        self.http = http
        self.app_id = app_id
        self.key_path = key_path

    def _request(self, method: str, path: str, bearer: str, **kwargs) -> httpx.Response:
        try:
            response = self.http.request(
                method, GITHUB_API + path, headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {bearer}",
                    "X-GitHub-Api-Version": "2026-03-10",
                }, follow_redirects=False, **kwargs,
            )
        except httpx.RequestError:
            raise _unavailable() from None
        if response.status_code in (404, 422):
            raise _denied()
        if response.status_code == 403 and (
            "retry-after" not in response.headers
            and response.headers.get("x-ratelimit-remaining") != "0"
        ):
            raise _denied()
        if not response.is_success:
            raise _unavailable()
        return response

    def issue_token(
        self, installation_id: int, repository_id: int, *, permissions: dict[str, str],
    ) -> InstallationToken:
        now = datetime.now(UTC)
        response = self._request(
            "POST", f"/app/installations/{installation_id}/access_tokens",
            _app_jwt(self.app_id, self.key_path, now),
            json={"repository_ids": [repository_id], "permissions": permissions},
        )
        try:
            token = InstallationToken.model_validate_json(response.content)
        except ValidationError:
            raise _unavailable() from None
        if (
            not token.token.get_secret_value()
            or not now < token.expires_at <= now + timedelta(minutes=65)
        ):
            raise _unavailable()
        return token

    def verify_repository(self, installation_id: int, repository_id: int, base_branch: str) -> None:
        token = self.issue_token(installation_id, repository_id, permissions={"contents": "read"})
        bearer = token.token.get_secret_value()
        try:
            response = self._request("GET", "/installation/repositories?per_page=2", bearer)
            repos = RepositoryList.model_validate_json(response.content)
            repository_ids = [repo.id for repo in repos.repositories]
            if repos.total_count != 1 or repository_ids != [repository_id]:
                raise _denied()
            repo = repos.repositories[0].full_name
            ref = quote(base_branch, safe="/")
            response = self._request("GET", f"/repos/{repo}/git/ref/heads/{ref}", bearer)
            if BranchRef.model_validate_json(response.content).ref != f"refs/heads/{base_branch}":
                raise _denied()
        except ValidationError:
            raise _unavailable() from None
        finally:
            # Verification has no further use for this credential.
            try:
                self._request("DELETE", "/installation/token", bearer)
            except ApiError:
                # GitHub expires the repository-scoped credential if revocation fails.
                pass
