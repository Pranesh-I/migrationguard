"""Run the ShopSphere email-drop scenario through the MigrationGuard API."""

import argparse
import json
import sys
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from uuid import UUID, uuid4

from browser_api import BrowserAPI
from import_snapshot import _NoRedirect

MIGRATION = "01-drop-user-email.sql"
BASELINE = {
    "manifest_version": 1,
    "postgres_major": 16,
    "unsupported_features": [],
    "schemas": [{
        "name": "public",
        "tables": [{
            "name": "users",
            "columns": [
                {"name": "id", "position": 1, "type": "bigint", "nullable": False,
                 "default": None, "identity": "d", "generated": None},
                {"name": "email", "position": 2, "type": "text", "nullable": False,
                 "default": None, "identity": None, "generated": None},
            ],
            "constraints": [],
            "indexes": [],
        }],
    }],
}
SERVICES = {"user": "email", "order": "email", "payment": "id"}


class DemoError(RuntimeError):
    """An actionable demo failure that can be printed without credentials."""


def cleanup(api, path, method):
    try:
        api.request(path, method=method)
    except (URLError, OSError):
        print("A temporary credential could not be revoked. Use the disposable demo stack.",
              file=sys.stderr)


def ingest(api, environment_id, snapshot_hash, project_id):
    telemetry = build_opener(_NoRedirect())
    versions = {}
    for name, column in SERVICES.items():
        service = api.request(f"/projects/{project_id}/services", {"slug": name})
        version = f"{name}-v1"
        deployment = api.request(f"/environments/{environment_id}/deployments", {
            "action": "deploy", "service_id": service["id"], "version": version,
        })
        versions[service["id"]] = (name, version)
        credential = api.request(f"/services/{service['id']}/telemetry-tokens", {
            "environment_id": environment_id,
        })
        try:
            # Use the server's deployment time for this synthetic observation.
            # It belongs to the active version even when the client clock differs.
            timestamp = deployment["started_at"]
            payload = {
                "batch_id": str(uuid4()), "sent_at": timestamp, "version": version,
                "snapshot_sha256": snapshot_hash,
                "coverage": {"seen": 1, "unresolved": 0, "dropped": 0},
                "observations": [{
                    "schema": "public", "table": "users", "column": column,
                    "kind": "column", "operation": "SELECT", "observed_at": timestamp, "count": 1,
                }],
            }
            request = Request(
                f"{api.origin}/api/v1/telemetry/query-batches",
                data=json.dumps(payload).encode(),
                headers={
                    "Authorization": f"Bearer {credential['token']}",
                    "Content-Type": "application/json",
                },
            )
            with telemetry.open(request, timeout=15) as response:
                receipt = json.load(response)
            if receipt["duplicate"] or not receipt["snapshot_matches_baseline"]:
                raise DemoError("Telemetry must be recorded against the selected baseline")
        finally:
            cleanup(api, f"/telemetry-tokens/{credential['id']}", "DELETE")
    return versions


def read_report(api, job_id, timeout):
    deadline = monotonic() + timeout
    while (time_left := deadline - monotonic()) > 0:
        job = api.request(f"/jobs/{job_id}", timeout=min(15, time_left))
        if job["state"] == "FAILED":
            raise DemoError(f"Job {job_id} failed. Inspect its status and the worker logs.")
        if job["state"] == "COMPLETED":
            if not job["report_id"]:
                raise DemoError(f"Completed job {job_id} has no report")
            return api.request(f"/reports/{UUID(job['report_id'])}")
        sleep(min(1, max(0, deadline - monotonic())))
    raise DemoError(f"Job {job_id} did not finish in time. Check the worker and dispatcher.")


def summarize(report, job_id, versions):
    if report["job_id"] != str(job_id) or report["verdict"] != "BLOCK":
        raise DemoError("Expected a BLOCK report for the submitted email drop")
    findings = [
        item for item in report["findings"]
        if item["rule_id"] == "schema.drop_column"
        and item["object_key"] == {
            "schema": "public", "table": "users", "kind": "column", "name": "email",
        }
    ]
    if len(findings) != 1:
        raise DemoError("Expected one finding for dropping public.users.email")
    affected = set()
    for item in findings[0]["affected_versions"]:
        expected = versions.get(item["service_id"])
        if expected is None or expected[1] != item["version"]:
            raise DemoError("Report referenced an unexpected service version")
        if not any(record["source"] == "observed" for record in item["dependencies"]):
            raise DemoError("Expected observed telemetry in the finding")
        affected.add(expected)
    if affected != {("user", "user-v1"), ("order", "order-v1")}:
        raise DemoError("Expected exactly the User and Order service versions to be affected")
    return {
        "job_id": str(job_id), "report_id": report["report_id"], "verdict": report["verdict"],
        "coverage": report["coverage"], "rule_id": findings[0]["rule_id"],
        "affected_services": [{"slug": name, "version": version}
                              for name, version in sorted(affected)],
    }


def demo(api, sql, timeout):
    slug = f"shopsphere-{uuid4().hex}"
    api.register({
        "email": f"{slug}@example.test", "password": token_urlsafe(32), "org_slug": slug,
    })
    try:
        project = api.request(f"/orgs/{slug}/projects", {"slug": "shopsphere"})
        environment = api.request(f"/projects/{project['id']}/environments", {
            "name": "ShopSphere API demo", "target_key": "shopsphere-demo",
            "allowed_schemas": ["public"],
        })
        scope = f"/environments/{environment['id']}"
        baseline = api.request(f"{scope}/snapshots", BASELINE)
        api.request(f"{scope}/baseline", {"snapshot_id": baseline["id"]})
        versions = ingest(api, environment["id"], baseline["sha256"], project["id"])
        migration = api.request(f"{scope}/migrations", {"files": [{"path": MIGRATION, "sql": sql}]})
        submitted = api.request(f"/migrations/{migration['id']}/analyses", {})
        job_id = UUID(submitted["job_id"])
        result = summarize(read_report(api, job_id, timeout), job_id, versions)
        return {"org_slug": slug, "environment_id": environment["id"], **result}
    finally:
        cleanup(api, "/auth/logout", "POST")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="http://localhost:8080", help="MigrationGuard origin")
    parser.add_argument("--timeout", type=int, default=90, help="Job polling deadline in seconds")
    args = parser.parse_args()
    origin = args.origin.rstrip("/")
    parts = urlsplit(origin)
    if (
        not parts.hostname or parts.username is not None or parts.query or parts.fragment
        or parts.path or (parts.scheme != "https" and not (
            parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        ))
    ):
        parser.error("Use an HTTPS origin or a loopback HTTP origin without a path")
    if args.timeout < 1:
        parser.error("--timeout must be positive")

    try:
        fixture = Path(__file__).resolve().parents[1] / "demo/shopsphere/migrations" / MIGRATION
        result = demo(BrowserAPI(origin), fixture.read_text(encoding="utf-8"), args.timeout)
    except DemoError as error:
        parser.exit(1, f"API demo failed. {error}\n")
    except HTTPError as error:
        path = urlsplit(error.url).path
        parser.exit(1, f"API demo failed with HTTP {error.code} at {path}.\n")
    except (URLError, OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f"API demo failed ({type(error).__name__}). Check the local stack.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
