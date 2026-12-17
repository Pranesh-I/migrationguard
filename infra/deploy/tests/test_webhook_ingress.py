import importlib.util
import ssl
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("pwd", reason="Webhook ingress is Linux-only")
spec = importlib.util.spec_from_file_location(
    "webhook_ingress", Path(__file__).resolve().parents[1] / "webhook-ingress.py"
)
ingress = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ingress)


def test_public_dns_delay_is_retried_with_tls_and_signed_probe(monkeypatch):
    calls = []

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url):
            calls.append(url)
            if len(calls) == 1:
                raise httpx.ConnectError("DNS is not ready")
            return SimpleNamespace(status_code=404)

        def post(self, url, *, content, headers):
            import hashlib
            import hmac

            expected = hmac.new(b"fixture-secret", content, hashlib.sha256).hexdigest()
            assert headers["X-Hub-Signature-256"] == "sha256=" + expected
            assert headers["X-GitHub-Event"] == "ping"
            return SimpleNamespace(status_code=204)

    def client(**kwargs):
        assert isinstance(kwargs["verify"], ssl.SSLContext)
        assert kwargs["verify"].verify_mode == ssl.CERT_REQUIRED
        assert kwargs["verify"].check_hostname is True
        return Client()

    delays = []
    monkeypatch.setattr(ingress.httpx, "Client", client)
    monkeypatch.setattr(ingress, "sleep", delays.append)
    ingress.verify_public("https://fixture.trycloudflare.com", "fixture-secret")
    assert len(calls) == 2 and delays == [5]


def test_unready_public_endpoint_never_updates_github(monkeypatch):
    monkeypatch.setattr(ingress, "settings", lambda: {"GITHUB_WEBHOOK_SECRET": "fixture"})
    monkeypatch.setattr(ingress, "verify_origin", lambda _: None)

    def unready(*args):
        raise RuntimeError("Public endpoint unavailable")

    monkeypatch.setattr(ingress, "verify_public", unready)
    with pytest.raises(RuntimeError, match="Public endpoint unavailable"):
        ingress.cutover("https://fixture.trycloudflare.com")


def test_tunnel_rejects_legacy_shared_or_unexpected_identity(monkeypatch):
    for uid, gid in ((999, 999), (18061, 999), (999, 18061), (0, 0)):
        monkeypatch.setattr(
            ingress.pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=uid, pw_gid=gid),
        )
        with pytest.raises(ValueError, match="reserved host identity"):
            ingress.tunnel_account()
    approved = SimpleNamespace(pw_uid=18061, pw_gid=18061)
    monkeypatch.setattr(ingress.pwd, "getpwnam", lambda _: approved)
    assert ingress.tunnel_account() is approved
