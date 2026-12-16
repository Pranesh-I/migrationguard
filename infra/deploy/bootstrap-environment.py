"""Create a private operator account and a separately scoped runner identity."""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from secrets import token_urlsafe
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from browser_api import BrowserAPI  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=("staging", "production"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true", help="Resume a private pending bootstrap")
    args = parser.parse_args()
    if os.name != "posix" or os.geteuid() != 0:
        parser.error("Run on the platform VM as its administrator")
    output = args.output.resolve()
    if output.exists():
        parser.error("Identity already exists; inspect/rotate it rather than replacing it")
    repo = Path(__file__).resolve().parents[2]
    if output == repo or repo in output.parents:
        parser.error("Private identity material must be outside the checkout")
    origin = f"https://{args.environment}.migrationguard.test"
    api = BrowserAPI(origin)
    slug = f"migrationguard-{args.environment}"
    email = f"operator-{args.environment}@migrationguard.test"
    pending = output.with_suffix(".pending.json")
    if pending.exists() and not args.resume:
        parser.error("Pending identity exists; inspect it, then use --resume")
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def save(path, record):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(record, file)

    if pending.exists():
        if pending.is_symlink() or pending.stat().st_mode & 0o077:
            parser.error("Pending identity must be a private regular file")
        record = json.loads(pending.read_text())
        if record["origin"] != origin or record["email"] != email or record["org"] != slug:
            parser.error("Pending identity belongs to another environment")
    else:
        record = {"origin": origin, "email": email, "password": token_urlsafe(48), "org": slug}
        save(pending, record)
    try:
        api.register({"email": email, "password": record["password"], "org_slug": slug})
    except HTTPError as error:
        if not args.resume or error.code != 409:
            raise
        api.login(email, record["password"])
    try:
        project = api.find(f"/orgs/{slug}/projects", slug="migrationguard")
        project = project or api.request(f"/orgs/{slug}/projects", {"slug": "migrationguard"})
        environment = api.find(f"/projects/{project['id']}/environments", name=args.environment)
        environment = environment or api.request(f"/projects/{project['id']}/environments", {
            "name": args.environment, "target_key": f"mg-{args.environment}-local",
            "allowed_schemas": ["public"],
        })
        identity = record.get("runner") or api.request(
            f"/internal/runner/environments/{environment['id']}/credentials", {},
        )
        record.update(project_id=project["id"], environment_id=environment["id"], runner=identity)
        save(pending, record)
        pending.rename(output)
        print(json.dumps({"origin": origin, "environment_id": environment["id"],
                          "credential_id": identity["id"],
                          "credential_sha256": hashlib.sha256(
                              identity["token"].encode(),
                          ).hexdigest()}))
    finally:
        api.request("/auth/logout", method="POST")


if __name__ == "__main__":
    main()
