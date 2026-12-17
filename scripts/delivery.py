"""Verify release provenance and transport a bounded delivery request over pinned SSH."""

import argparse
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener

from release import CHECKS, DIGEST, SHA, TAG, NoRedirect, validate_ci

REPOSITORY = "Pranesh-I/migrationguard"
MANIFEST_KEYS = {
    "schema_version",
    "repository",
    "tag",
    "commit",
    "ci",
    "build_run_id",
    "build_attempt",
    "platform",
    "migration_head",
    "created_at",
    "images",
}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def positive(value):
    return type(value) is int and value > 0


class GitHub:
    def __init__(self, token):
        self.token = token

    def read(self, path, *, binary=False, limit=2 * 1024 * 1024):
        # Actions artifact ZIPs use the standard GitHub API media type even
        # though their redirected response is binary. Release assets use octet-stream.
        accept = (
            "application/octet-stream"
            if binary and "/releases/assets/" in path
            else "application/vnd.github+json"
        )
        request = Request(
            "https://api.github.com" + path,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": accept,
                "User-Agent": "MigrationGuard-delivery",
                "X-GitHub-Api-Version": "2026-03-10",
            },
        )
        for _ in range(4):
            try:
                with build_opener(NoRedirect()).open(request, timeout=20) as response:
                    raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise ValueError("GitHub evidence exceeds its size limit")
                return raw if binary else json.loads(raw)
            except HTTPError as error:
                location = error.headers.get("Location", "")
                hostname = urlsplit(location).hostname or ""
                if not (
                    binary
                    and error.code in {301, 302, 307, 308}
                    and urlsplit(location).scheme == "https"
                    and (
                        hostname
                        in {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
                        or hostname.endswith(".blob.core.windows.net")
                    )
                ):
                    raise ValueError("GitHub delivery evidence is unavailable") from None
                request = Request(location)  # Never forward the API credential to blob storage.
        raise ValueError("Too many artifact redirects")


def validate_manifest(value):
    if (
        set(value) != MANIFEST_KEYS
        or value["schema_version"] != 1
        or value["repository"] != REPOSITORY
        or value["platform"] != "linux/amd64"
        or not TAG.fullmatch(value["tag"])
        or not SHA.fullmatch(value["commit"])
        or not positive(value["build_run_id"])
        or not positive(value["build_attempt"])
        or set(value["images"]) != {"backend", "web"}
    ):
        raise ValueError("Unexpected deployment manifest identity")
    for role, reference in value["images"].items():
        name, _, sha = reference.partition("@")
        if name != f"ghcr.io/{REPOSITORY.lower()}/{role}" or not DIGEST.fullmatch(sha):
            raise ValueError("Expected role-specific GHCR digest references")
    if set(value["ci"]) != {"run_id", "attempt", "url", "checks"}:
        raise ValueError("Unexpected CI evidence")
    if not positive(value["ci"]["run_id"]) or not positive(value["ci"]["attempt"]):
        raise ValueError("Expected immutable CI run/attempt identity")
    if set(value["ci"]["checks"]) != CHECKS or len(value["ci"]["checks"]) != len(CHECKS):
        raise ValueError("Missing required CI checks")
    expected_url = f"https://github.com/{REPOSITORY}/actions/runs/{value['ci']['run_id']}"
    if (
        not re.fullmatch(r"[a-z0-9_]{1,128}", value["migration_head"])
        or value["ci"]["url"] != expected_url
    ):
        raise ValueError("Invalid migration or CI reference")
    if datetime.fromisoformat(value["created_at"].replace("Z", "+00:00")).tzinfo is None:
        raise ValueError("Release timestamp must include its timezone")
    return value


def peel_tag(client, tag):
    item = client.read(f"/repos/{REPOSITORY}/git/ref/tags/{quote(tag, safe='')}")["object"]
    for _ in range(5):
        if item["type"] == "commit" and SHA.fullmatch(item["sha"]):
            return item["sha"]
        if item["type"] != "tag" or not SHA.fullmatch(item["sha"]):
            break
        item = client.read(f"/repos/{REPOSITORY}/git/tags/{item['sha']}")["object"]
    raise ValueError("Version tag does not resolve to a commit")


def trusted_run(run, path, commit=None):
    if (
        run.get("path") != path
        or (run.get("head_repository") or {}).get("full_name") != REPOSITORY
        or (commit is not None and run.get("head_sha") != commit)
    ):
        raise ValueError("Unexpected workflow provenance")


def verify_release(client, tag, expected_hash=None):
    if not TAG.fullmatch(tag):
        raise ValueError("Expected a version tag")
    release = client.read(f"/repos/{REPOSITORY}/releases/tags/{quote(tag, safe='')}")
    assets = [item for item in release["assets"] if item["name"] == "deployment-manifest.json"]
    if release["draft"] or release["tag_name"] != tag or len(assets) != 1:
        raise ValueError("Release must have one published deployment manifest")
    asset = assets[0]
    if asset["size"] > 65536 or not DIGEST.fullmatch(asset.get("digest") or ""):
        raise ValueError("Release asset lacks a bounded integrity digest")
    raw = client.read(
        f"/repos/{REPOSITORY}/releases/assets/{asset['id']}", binary=True, limit=65536
    )
    sha = digest(raw)
    if asset["digest"] != "sha256:" + sha or (expected_hash and sha != expected_hash):
        raise ValueError("Release manifest bytes changed")
    manifest = validate_manifest(json.loads(raw))
    if manifest["tag"] != tag or peel_tag(client, tag) != manifest["commit"]:
        raise ValueError("Release tag and source commit differ")
    comparison = client.read(f"/repos/{REPOSITORY}/compare/{manifest['commit']}...main")
    if comparison["merge_base_commit"]["sha"] != manifest["commit"]:
        raise ValueError("Release source is outside main")
    ci = manifest["ci"]
    record = client.read(
        f"/repos/{REPOSITORY}/actions/runs/{ci['run_id']}/attempts/{ci['attempt']}"
    )
    jobs = client.read(
        f"/repos/{REPOSITORY}/actions/runs/{ci['run_id']}/attempts/"
        f"{ci['attempt']}/jobs?per_page=100"
    )["jobs"]
    if validate_ci(record, jobs, REPOSITORY, manifest["commit"]) != ci:
        raise ValueError("Manifest CI provenance differs")
    run = client.read(
        f"/repos/{REPOSITORY}/actions/runs/{manifest['build_run_id']}/attempts/"
        f"{manifest['build_attempt']}"
    )
    trusted_run(run, ".github/workflows/release.yml", manifest["commit"])
    if run["event"] != "push" or run["status"] != "completed" or run["conclusion"] != "success":
        raise ValueError("Release publisher did not complete successfully")
    return manifest, sha


def verify_delivery_job(client, run_id, attempt, environment):
    if (
        not positive(run_id)
        or not positive(attempt)
        or environment not in {"staging", "production"}
    ):
        raise ValueError("Invalid delivery context")
    run = client.read(f"/repos/{REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}")
    trusted_run(run, ".github/workflows/deploy.yml")
    if (
        run["status"] != "in_progress"
        or run["head_branch"] != "main"
        or run["event"] != ("workflow_run" if environment == "staging" else "workflow_dispatch")
    ):
        raise ValueError("Delivery must come from the approved main workflow")
    compare = client.read(f"/repos/{REPOSITORY}/compare/{run['head_sha']}...main")
    if compare["merge_base_commit"]["sha"] != run["head_sha"]:
        raise ValueError("Delivery workflow source is outside main")
    jobs = client.read(
        f"/repos/{REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
    )
    if not any(
        job["name"] == f"deliver-{environment}" and job["status"] == "in_progress"
        for job in jobs["jobs"]
    ):
        raise ValueError("Expected an active delivery job")
    if environment == "production":
        reviews = client.read(f"/repos/{REPOSITORY}/actions/runs/{run_id}/approvals")
        if not any(
            review["state"] == "approved"
            and review["user"]["login"] == "Pranesh-I"
            and any(env["name"] == "production" for env in review["environments"])
            for review in reviews
        ):
            raise ValueError("Production requires recorded environment approval")


def staging_receipt(client, sha):
    query = urlencode(
        {"event": "workflow_run", "status": "success", "branch": "main", "per_page": 50}
    )
    runs = client.read(f"/repos/{REPOSITORY}/actions/workflows/deploy.yml/runs?{query}")[
        "workflow_runs"
    ]
    for run in runs:
        trusted_run(run, ".github/workflows/deploy.yml")
        assets = client.read(f"/repos/{REPOSITORY}/actions/runs/{run['id']}/artifacts?per_page=100")
        for item in assets["artifacts"]:
            if item["name"] != f"delivery-staging-{sha}-{run['run_attempt']}" or item["expired"]:
                continue
            raw = client.read(
                f"/repos/{REPOSITORY}/actions/artifacts/{item['id']}/zip", binary=True, limit=65536
            )
            if item.get("digest") != "sha256:" + digest(raw):
                raise ValueError("Staging receipt artifact integrity differs")
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                if (
                    archive.namelist() != ["receipt.json"]
                    or archive.getinfo("receipt.json").file_size > 32768
                ):
                    raise ValueError("Unexpected staging receipt archive")
                return json.loads(archive.read("receipt.json"))
    raise ValueError("No successful staging receipt for this exact manifest")


def prepare(client, event, event_name, folder):
    environment = "staging" if event_name == "workflow_run" else "production"
    release_run_id = None
    if event_name == "workflow_run":
        run = event["workflow_run"]
        trusted_run(run, ".github/workflows/release.yml")
        if run["conclusion"] != "success" or run["event"] != "push":
            raise ValueError("Only successful versioned releases trigger staging")
        tag = run["head_branch"]
        release_run_id = run["id"]
    elif event_name == "workflow_dispatch":
        tag = event["inputs"]["release_tag"]
    else:
        raise ValueError("Unsupported delivery event")
    manifest, sha = verify_release(client, tag)
    if release_run_id and manifest["build_run_id"] != release_run_id:
        raise ValueError("Release event and manifest build differ")
    request = {
        "environment": environment,
        "tag": tag,
        "manifest_sha256": sha,
        "staging_receipt": staging_receipt(client, sha) if environment == "production" else None,
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "request.json").write_text(json.dumps(request) + "\n")
    prefix = (
        f"migrationguard-delivery-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    )
    label = prefix + "-" + secrets.token_hex(12)
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        stream.write(f"environment={environment}\nexecutor={label}\nmanifest_sha256={sha}\n")


def send(folder, output):
    request = json.loads((folder / "request.json").read_text())
    environment = request["environment"]
    address = {"staging": "192.168.112.10", "production": "192.168.112.11"}[environment]
    if os.environ["DEPLOY_HOST"] != address or os.environ["DEPLOY_USER"] != "mg-deploy":
        raise ValueError("Deployment host identity differs")
    request.update(
        token=os.environ["GH_TOKEN"],
        workflow_run_id=int(os.environ["GITHUB_RUN_ID"]),
        workflow_attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]),
    )
    with tempfile.TemporaryDirectory(prefix="migrationguard-ssh-") as temp:
        root = Path(temp)
        for name, content in (
            ("key", os.environ["DEPLOY_SSH_KEY"]),
            ("known_hosts", os.environ["DEPLOY_KNOWN_HOSTS"]),
        ):
            path = root / name
            path.write_text(content + ("\n" if not content.endswith("\n") else ""))
            path.chmod(0o600)
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"GH_TOKEN", "GITHUB_TOKEN", "DEPLOY_SSH_KEY"}
        }
        result = subprocess.run(
            [
                "ssh",
                "-F",
                "/dev/null",
                "-i",
                str(root / "key"),
                "-o",
                f"UserKnownHostsFile={root / 'known_hosts'}",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=10",
                "mg-deploy@" + address,
                "sudo -n /usr/local/sbin/migrationguard-deliver",
            ],
            input=json.dumps(request).encode(),
            capture_output=True,
            env=env,
            timeout=1200,
            check=True,
        )
    receipt = json.loads(result.stdout)
    if (
        receipt["payload"]["environment"] != environment
        or receipt["payload"]["manifest_sha256"] != request["manifest_sha256"]
    ):
        raise ValueError("Host delivery receipt differs")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(receipt, indent=2) + "\n")
    print("Verified host delivery receipt recorded")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "send"))
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(
                GitHub(os.environ["GH_TOKEN"]),
                json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()),
                os.environ["GITHUB_EVENT_NAME"],
                args.folder,
            )
        else:
            if args.output is None:
                parser.error("send requires --output")
            send(args.folder, args.output)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        parser.exit(1, "Delivery verification failed; inspect bounded host status\n")


if __name__ == "__main__":
    main()
