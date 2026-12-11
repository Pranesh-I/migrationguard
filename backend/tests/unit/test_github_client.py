from base64 import urlsafe_b64decode
from datetime import UTC, datetime, timedelta
from json import loads

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.core.errors import ApiError
from app.integrations.github.client import GitHubClient

pytestmark = pytest.mark.unit


def test_verification_signs_app_jwt_and_revokes_repository_only_token(tmp_path):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / "app.pem"
    key_path.write_bytes(private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    calls = []

    def request(req):
        assert req.url.host == "api.github.com"
        calls.append((req.method, req.url.path))
        authorization = req.headers["Authorization"]
        if req.method == "POST":
            assert loads(req.content) == {
                "repository_ids": [30], "permissions": {"contents": "read"},
            }
            head, claims, signature = authorization.removeprefix("Bearer ").split(".")
            private.public_key().verify(
                urlsafe_b64decode(signature + "=="), f"{head}.{claims}".encode(),
                padding.PKCS1v15(), hashes.SHA256(),
            )
            claims = loads(urlsafe_b64decode(claims + "=="))
            assert claims["iss"] == "20" and claims["exp"] - claims["iat"] < 600
            return httpx.Response(201, json={
                "token": "test-installation-credential",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            })
        assert authorization == "Bearer test-installation-credential"
        if req.url.path == "/installation/repositories":
            return httpx.Response(200, json={
                "total_count": 1, "repositories": [{"id": 30, "full_name": "owner/demo"}],
            })
        if req.method == "GET":
            return httpx.Response(200, json={"ref": "refs/heads/release/main"})
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(request)) as http:
        GitHubClient(http, 20, key_path).verify_repository(10, 30, "release/main")
    assert calls == [
        ("POST", "/app/installations/10/access_tokens"),
        ("GET", "/installation/repositories"),
        ("GET", "/repos/owner/demo/git/ref/heads/release/main"),
        ("DELETE", "/installation/token"),
    ]


@pytest.mark.parametrize(("status", "expected"), [(404, 404), (422, 404), (429, 503)])
def test_unauthorized_or_unavailable_installation(monkeypatch, tmp_path, status, expected):
    monkeypatch.setattr("app.integrations.github.client._app_jwt", lambda *args: "test-jwt")
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status))) as http:
        with pytest.raises(ApiError) as error:
            GitHubClient(http, 20, tmp_path / "unused").verify_repository(10, 30, "main")
    assert error.value.status_code == expected
