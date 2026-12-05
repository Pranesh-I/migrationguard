"""Import an exported PostgreSQL schema and optionally select it as the baseline."""

import argparse
import json
import os
from getpass import getpass
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener
from uuid import UUID

MAX_MANIFEST_BYTES = 2 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="JSON file created by the collector")
    parser.add_argument("--environment-id", type=UUID, required=True)
    parser.add_argument("--email", required=True, help="MigrationGuard admin email")
    parser.add_argument("--origin", default="http://localhost:8080")
    parser.add_argument("--select-baseline", action="store_true")
    args = parser.parse_args()

    parts = urlsplit(args.origin)
    if (
        not parts.hostname or parts.username is not None or parts.query or parts.fragment
        or parts.path not in {"", "/"}
        or (parts.scheme != "https" and not (
            parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        ))
    ):
        parser.error("Use an HTTPS origin or a loopback HTTP origin without a path")
    origin = args.origin.rstrip("/")
    api = origin + "/api/v1"
    opener = build_opener(HTTPCookieProcessor(CookieJar()), _NoRedirect())

    def send(path, body=None):
        headers = {}
        if body is not None:
            csrf = send("/auth/csrf")["csrf_token"]
            headers = {
                "Origin": origin, "X-CSRF-Token": csrf, "Content-Type": "application/json",
            }
        with opener.open(Request(api + path, data=body, headers=headers), timeout=15) as response:
            return json.load(response)

    snapshot_id = None
    try:
        with args.manifest.open("rb") as file:
            manifest = file.read(MAX_MANIFEST_BYTES + 1)
        if not manifest or len(manifest) > MAX_MANIFEST_BYTES:
            parser.exit(1, "Manifest must contain 1 byte to 2 MiB\n")
        password = os.environ.get("MIGRATIONGUARD_IMPORT_PASSWORD") or getpass("Admin password: ")
        send("/auth/login", json.dumps({"email": args.email, "password": password}).encode())
        scope = f"/environments/{args.environment_id}"
        imported = send(scope + "/snapshots", manifest)
        snapshot_id = UUID(imported["id"])
        result = {"snapshot": imported}
        if args.select_baseline:
            payload = json.dumps({"snapshot_id": str(snapshot_id)}).encode()
            result["baseline"] = send(scope + "/baseline", payload)
    except (HTTPError, URLError, OSError, ValueError, KeyError) as error:
        detail = f" (HTTP {error.code})" if isinstance(error, HTTPError) else ""
        imported_note = f" Snapshot {snapshot_id} was imported." if snapshot_id else ""
        parser.exit(1, f"Snapshot command failed{detail}.{imported_note}\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
