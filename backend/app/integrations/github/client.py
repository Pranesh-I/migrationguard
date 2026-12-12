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


class GitHubResponseTooLarge(RuntimeError):
    """GitHub returned more decoded bytes than the caller can accept."""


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

    def _request(
        self, method: str, path: str, bearer: str, *, max_bytes: int | None = None, **kwargs,
    ) -> httpx.Response:
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {bearer}",
            "X-GitHub-Api-Version": "2026-03-10",
        }
        try:
            with self.http.stream(
                method, GITHUB_API + path, headers=headers, follow_redirects=False, **kwargs,
            ) as response:
                self._check_status(response)
                if max_bytes is None:
                    response.read()
                    return response
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=16_384):
                    if len(body) + len(chunk) > max_bytes:
                        raise GitHubResponseTooLarge()
                    body.extend(chunk)
                return httpx.Response(response.status_code, content=bytes(body))
        except httpx.RequestError:
            raise _unavailable() from None

    @staticmethod
    def _check_status(response: httpx.Response) -> None:
        if response.status_code in (404, 422):
            raise _denied()
        if response.status_code == 403 and (
            "retry-after" not in response.headers
            and response.headers.get("x-ratelimit-remaining") != "0"
        ):
            raise _denied()
        if not response.is_success:
            raise _unavailable()

    def get(self, token: InstallationToken, path: str, *, max_bytes: int) -> bytes:
        return self._request(
            "GET", path, token.token.get_secret_value(), max_bytes=max_bytes,
        ).content

    def post(self, token: InstallationToken, path: str, *, payload: dict, max_bytes: int) -> bytes:
        return self._request(
            "POST", path, token.token.get_secret_value(), max_bytes=max_bytes, json=payload,
        ).content

    def repository(self, token: InstallationToken, repository_id: int) -> Repository:
        try:
            repos = RepositoryList.model_validate_json(self.get(
                token, "/installation/repositories?per_page=2", max_bytes=262_144,
            ))
        except (ValidationError, GitHubResponseTooLarge):
            raise _unavailable() from None
        if repos.total_count != 1 or [repo.id for repo in repos.repositories] != [repository_id]:
            raise _denied()
        return repos.repositories[0]

    def revoke_token(self, token: InstallationToken) -> None:
        try:
            self._request("DELETE", "/installation/token", token.token.get_secret_value())
        except ApiError:
            # GitHub expires the repository-scoped credential if revocation fails.
            pass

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
        try:
            repo = self.repository(token, repository_id).full_name
            ref = quote(base_branch, safe="/")
            response = self.get(token, f"/repos/{repo}/git/ref/heads/{ref}", max_bytes=262_144)
            if BranchRef.model_validate_json(response).ref != f"refs/heads/{base_branch}":
                raise _denied()
        except (ValidationError, GitHubResponseTooLarge):
            raise _unavailable() from None
        finally:
            self.revoke_token(token)
