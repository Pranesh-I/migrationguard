"""Maintain a webhook-only public tunnel with verified TLS to the local origin."""

import hashlib
import hmac
import http.client
import json
import logging
import os
import pwd
import re
import signal
import socket
import ssl
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import sleep
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.integrations.github.client import _app_jwt  # noqa: E402

PATH = "/api/v1/webhooks/github"
STATE = Path("/etc/migrationguard/webhook-ingress-state.json")
TUNNEL_UID = 18061
TUNNEL_GID = 18061


def settings():
    return dict(
        line.split("=", 1)
        for line in Path(
            "/etc/migrationguard/secrets/platform.env",
        )
        .read_text()
        .splitlines()
        if line and not line.startswith("#")
    )


def verify_origin(secret):
    body = b'{"zen":"MigrationGuard webhook origin readiness"}'
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    connection = http.client.HTTPConnection("staging.migrationguard.test", timeout=10)
    connection.sock = ssl.create_default_context().wrap_socket(
        socket.create_connection(("127.0.0.1", 8443), timeout=10),
        server_hostname="staging.migrationguard.test",
    )
    try:
        connection.request(
            "POST",
            PATH,
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "ping",
                "X-GitHub-Delivery": str(uuid4()),
                "X-Hub-Signature-256": "sha256=" + signature,
            },
        )
        response = connection.getresponse()
        response.read(4096)
        if response.status != 204:
            raise ValueError("Local webhook origin did not accept its signed probe")
    finally:
        connection.close()


def verify_public(origin, secret):
    """Do not point GitHub at a tunnel until its public DNS and TLS route work."""
    body = b'{"zen":"MigrationGuard public webhook readiness"}'
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    with httpx.Client(verify=ssl.create_default_context(), trust_env=False, timeout=15) as client:
        for attempt in range(180):
            try:
                if client.get(origin + "/").status_code != 404:
                    raise ValueError("Unexpected public application route")
                response = client.post(
                    origin + PATH,
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "X-GitHub-Event": "ping",
                        "X-GitHub-Delivery": str(uuid4()),
                        "X-Hub-Signature-256": "sha256=" + signature,
                    },
                )
                if response.status_code != 204:
                    raise ValueError("Public webhook readiness failed")
                return
            except (httpx.HTTPError, ValueError):
                if attempt == 179:
                    raise RuntimeError("Public tunnel did not become ready") from None
                sleep(5)


def cutover(origin):
    if not re.fullmatch(r"https://[a-z0-9-]+\.trycloudflare\.com", origin):
        raise ValueError("Unexpected public tunnel origin")
    config = settings()
    verify_origin(config["GITHUB_WEBHOOK_SECRET"])
    verify_public(origin, config["GITHUB_WEBHOOK_SECRET"])
    token = _app_jwt(
        int(config["GITHUB_APP_ID"]),
        Path("/etc/migrationguard/secrets/github-app.pem"),
        datetime.now(UTC),
    )
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2026-03-10",
    }
    with httpx.Client(verify=ssl.create_default_context(), trust_env=False, timeout=20) as client:
        current = client.get("https://api.github.com/app/hook/config", headers=headers)
        current.raise_for_status()
        state = (
            json.loads(STATE.read_text())
            if STATE.exists()
            else {
                "previous_url": current.json()["url"],
            }
        )
        response = client.patch(
            "https://api.github.com/app/hook/config",
            headers=headers,
            json={
                "url": origin + PATH,
                "content_type": "json",
                "insecure_ssl": "0",
                "secret": config["GITHUB_WEBHOOK_SECRET"],
            },
        )
        response.raise_for_status()
    state.update(
        url=origin + PATH, updated_at=datetime.now(UTC).isoformat(), origin_tls_verified=True
    )
    STATE.write_text(json.dumps(state, indent=2) + "\n")
    STATE.chmod(0o600)
    print(json.dumps({"event": "webhook_cutover", "origin_tls_verified": True}), flush=True)


def tunnel_account():
    account = pwd.getpwnam("mg-tunnel")
    if (account.pw_uid, account.pw_gid) != (TUNNEL_UID, TUNNEL_GID):
        raise ValueError("Webhook tunnel requires the reserved host identity")
    return account


def main():
    if (
        os.geteuid() != 0
        or Path("/etc/migrationguard/environment").read_text().strip() != "staging"
    ):
        raise ValueError("Webhook ingress belongs only on staging")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    account = tunnel_account()

    def isolate():
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)

    process = subprocess.Popen(
        [
            "/usr/local/bin/cloudflared",
            "tunnel",
            "--no-autoupdate",
            "--protocol",
            "http2",
            "--url",
            "https://127.0.0.1:8443",
            "--origin-server-name",
            "staging.migrationguard.test",
            "--http-host-header",
            "staging.migrationguard.test",
            "--origin-ca-pool",
            "/etc/ssl/certs/ca-certificates.crt",
            "--metrics",
            "127.0.0.1:20282",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        preexec_fn=isolate,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/var/lib/migrationguard-webhook"},
    )
    signal.signal(signal.SIGTERM, lambda *_: process.terminate())
    origin, configured = None, False
    try:
        for line in process.stdout:
            match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if match:
                origin = match.group()
            if origin and not configured and "Registered tunnel connection" in line:
                cutover(origin)
                configured = True
        if process.wait() != 0:
            raise RuntimeError("Tunnel stopped")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(
            json.dumps({"event": "webhook_ingress_failed", "type": type(error).__name__}),
            flush=True,
        )
        raise SystemExit(1)
