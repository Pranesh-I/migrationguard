"""Prepare the ShopSphere inventory, pinned snapshot, and local telemetry credentials."""

import argparse
import json
import os
from getpass import getpass
from http.cookiejar import CookieJar
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

from import_snapshot import MAX_MANIFEST_BYTES, _NoRedirect

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("user", "order", "payment")
STATE_FILE = "telemetry.json"


class BrowserAPI:
    def __init__(self, origin):
        self.origin = origin
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()), _NoRedirect())
        self.csrf = None

    def request(self, path, body=None):
        headers = {}
        if body is not None:
            if self.csrf is None:
                self.csrf = self.request("/auth/csrf")["csrf_token"]
            headers = {
                "Origin": self.origin, "X-CSRF-Token": self.csrf,
                "Content-Type": "application/json",
            }
        data = json.dumps(body).encode() if body is not None else None
        request = Request(f"{self.origin}/api/v1{path}", data=data, headers=headers)
        with self.opener.open(request, timeout=15) as response:
            return json.load(response)

    def login(self, email, password):
        account = self.request("/auth/login", {"email": email, "password": password})
        self.csrf = None  # The session cookie replaces the anonymous CSRF seed.
        return account

    def find(self, path, *, filters=None, **match):
        filters = dict(filters or {})
        while True:
            page = self.request(f"{path}?{urlencode(filters)}")
            found = next((
                row for row in page["items"]
                if all(row[field] == value for field, value in match.items())
            ), None)
            if found is not None or page["next_cursor"] is None:
                return found
            filters["cursor"] = page["next_cursor"]


def _save(state_path, state):
    # NamedTemporaryFile creates a private file and replace avoids a partially written token file.
    with NamedTemporaryFile("w", encoding="utf-8", dir=state_path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(state, file)
        except Exception:
            file.close()
            temporary.unlink()
            raise
    try:
        os.replace(temporary, state_path)
    finally:
        temporary.unlink(missing_ok=True)


def _snapshot(api, environment, manifest):
    path = f"/environments/{environment['id']}"
    snapshot_id = environment["baseline_snapshot_id"]
    if snapshot_id is not None:
        detail = api.request(f"/snapshots/{snapshot_id}")
        if detail["manifest"] == manifest:
            return detail
    snapshot = api.request(f"{path}/snapshots", manifest)
    api.request(f"{path}/baseline", {"snapshot_id": snapshot["id"]})
    return api.request(f"/snapshots/{snapshot['id']}")


def _bootstrap(api, org, manifest, state_path, rotate_tokens):
    projects = f"/orgs/{org}/projects"
    project = api.find(projects, slug="shopsphere") or api.request(
        projects, {"slug": "shopsphere"},
    )
    environments = f"/projects/{project['id']}/environments"
    fixture = {
        "name": "ShopSphere Demo", "target_key": "shopsphere-demo", "allowed_schemas": ["public"],
    }
    environment = api.find(environments, name=fixture["name"]) or api.request(
        environments, fixture,
    )
    if (
        environment["target_key"] != fixture["target_key"]
        or "public" not in environment["allowed_schemas"]
    ):
        raise ValueError("ShopSphere environment has a different target or schema allowlist")
    scope = {"origin": api.origin, "environment_id": environment["id"]}
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {
        **scope, "services": {},
    }
    if any(state[key] != value for key, value in scope.items()):
        raise ValueError("The local state file belongs to another environment")
    state["snapshot"] = _snapshot(api, environment, manifest)

    service_path = f"/projects/{project['id']}/services"
    deployment_path = f"/environments/{environment['id']}/deployments"
    for name in SERVICES:
        service = api.find(service_path, slug=name) or api.request(service_path, {"slug": name})
        version = f"{name}-v1"
        if api.find(
            deployment_path, filters={"active_only": "true"},
            service_id=service["id"], version=version,
        ) is None:
            api.request(deployment_path, {
                "action": "deploy", "service_id": service["id"], "version": version,
            })

        credential = state["services"].get(name)
        if credential is None or credential["service_id"] != service["id"]:
            credential = api.request(f"/services/{service['id']}/telemetry-tokens", {
                "environment_id": environment["id"],
            })
        elif rotate_tokens:
            credential = api.request(f"/telemetry-tokens/{credential['id']}/rotate", {})
        state["services"][name] = {**credential, "version": version}
        _save(state_path, state)
    return {
        "project_id": project["id"], "environment_id": environment["id"],
        "snapshot_id": state["snapshot"]["id"], "services": list(SERVICES),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--org", required=True, help="Organization slug for the demo inventory")
    parser.add_argument("--email", required=True, help="MigrationGuard admin email")
    parser.add_argument("--origin", default="http://localhost:8080")
    parser.add_argument("--state-dir", type=Path, default=ROOT / "secrets" / "shopsphere")
    parser.add_argument("--rotate-tokens", action="store_true")
    args = parser.parse_args()
    origin = args.origin.rstrip("/")
    parts = urlsplit(origin)
    if (
        not parts.hostname or parts.username is not None
        or parts.query or parts.fragment or parts.path
        or (parts.scheme != "https" and not (
            parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        ))
    ):
        parser.error("Use an HTTPS origin or a loopback HTTP origin without a path")
    slug_chars = "abcdefghijklmnopqrstuvwxyz0123456789-"
    if not args.org or any(char not in slug_chars for char in args.org):
        parser.error("Use a valid organization slug")
    state_dir = args.state_dir.resolve()
    if state_dir.is_relative_to(ROOT) and not state_dir.is_relative_to(ROOT / "secrets"):
        parser.error("Save telemetry state outside the repository or in secrets/")
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        with args.manifest.open("rb") as file:
            raw = file.read(MAX_MANIFEST_BYTES + 1)
        if not raw or len(raw) > MAX_MANIFEST_BYTES:
            parser.exit(1, "Manifest must contain 1 byte to 2 MiB\n")
        manifest = json.loads(raw)
        manifest.pop("collected_at", None)
        password = os.environ.get("MIGRATIONGUARD_DEMO_PASSWORD") or getpass("Admin password: ")
        api = BrowserAPI(origin)
        account = api.login(args.email, password)
        if not any(member["org_slug"] == args.org and member["role"] == "admin"
                   for member in account["memberships"]):
            parser.exit(1, "An administrator of the requested organization is required.\n")
        result = _bootstrap(api, args.org, manifest, state_dir / STATE_FILE, args.rotate_tokens)
    except (HTTPError, URLError, OSError, ValueError, TypeError, KeyError) as error:
        detail = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
        parser.exit(1, f"ShopSphere bootstrap failed ({detail}). Check target and local state.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
