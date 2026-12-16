"""Gate, build once, and publish digest-addressed MigrationGuard releases."""

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
CHECKS = {"backend", "integration", "frontend", "images", "security"}
TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-rc\.[1-9][0-9]*)?")
SHA = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
ROLES = ("backend", "web")


def run(*args, **kwargs):
    # Build/runtime child processes do not inherit the GitHub API credential.
    env = {key: value for key, value in os.environ.items()
           if key not in {"GH_TOKEN", "GITHUB_TOKEN"}}
    return subprocess.run(args, check=True, env=env, **kwargs)


def output(*args):
    return run(*args, capture_output=True, text=True).stdout.strip()


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api(path, *, missing=False):
    request = Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + os.environ["GH_TOKEN"],
        "Accept": "application/vnd.github+json", "User-Agent": "MigrationGuard-release",
        "X-GitHub-Api-Version": "2026-03-10",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            return json.load(response)
    except HTTPError as error:
        if missing and error.code == 404:
            return None
        raise ValueError("GitHub release evidence is unavailable") from None


def identity(repository, tag, commit):
    if not REPOSITORY.fullmatch(repository) or not TAG.fullmatch(tag) or not SHA.fullmatch(commit):
        raise ValueError("Expected repository, immutable commit and supported version tag")


def validate_ci(run_record, jobs, repository, commit):
    if (run_record.get("head_sha") != commit or run_record.get("head_branch") != "main"
            or run_record.get("event") != "push" or run_record.get("status") != "completed"
            or run_record.get("conclusion") != "success"
            or run_record.get("path") != ".github/workflows/ci.yml"
            or (run_record.get("head_repository") or {}).get("full_name") != repository):
        raise ValueError("The latest main CI run is not successful for this exact commit")
    required = [job for job in jobs if job.get("name") in CHECKS]
    if ({job["name"] for job in required} != CHECKS or len(required) != len(CHECKS)
            or any(job.get("status") != "completed" or job.get("conclusion") != "success"
                   for job in required)):
        raise ValueError("All five required CI jobs must succeed without skips")
    return {"run_id": run_record["id"], "attempt": run_record["run_attempt"],
            "url": run_record["html_url"], "checks": sorted(CHECKS)}


def remote_commit(repository, tag):
    obj = api(f"/repos/{repository}/git/ref/tags/{quote(tag, safe='')}")["object"]
    for _ in range(5):
        if obj["type"] == "commit" and SHA.fullmatch(obj["sha"]):
            return obj["sha"]
        if obj["type"] != "tag" or not SHA.fullmatch(obj["sha"]):
            break
        obj = api(f"/repos/{repository}/git/tags/{obj['sha']}")["object"]
    raise ValueError("Release tag does not resolve to a bounded commit reference")


def gate(repository, tag, commit):
    identity(repository, tag, commit)
    if output("git", "rev-parse", "HEAD") != commit or remote_commit(repository, tag) != commit:
        raise ValueError("Checkout, event commit and current remote tag must match")
    main = api(f"/repos/{repository}/git/ref/heads/main")["object"]["sha"]
    if output("git", "rev-parse", "refs/remotes/origin/main") != main:
        raise ValueError("Main changed during checkout; rerun the release")
    run("git", "merge-base", "--is-ancestor", commit, main, capture_output=True)
    query = urlencode({"head_sha": commit, "branch": "main", "event": "push", "per_page": 100})
    runs = api(f"/repos/{repository}/actions/workflows/ci.yml/runs?{query}")["workflow_runs"]
    if not runs:
        raise ValueError("No main push CI evidence for this commit")
    latest = max(runs, key=lambda item: item["id"])
    jobs, page = [], 1
    while True:
        batch = api(f"/repos/{repository}/actions/runs/{latest['id']}/attempts/"
                    f"{latest['run_attempt']}/jobs?per_page=100&page={page}")["jobs"]
        jobs.extend(batch)
        if len(batch) < 100:
            break
        page += 1
        if page > 10:
            raise ValueError("CI evidence exceeds its job limit")
    ci = validate_ci(latest, jobs, repository, commit)
    if api(f"/repos/{repository}/releases/tags/{quote(tag, safe='')}", missing=True) is not None:
        raise ValueError("A release already exists; never overwrite its manifest or images")
    return {"repository": repository, "tag": tag, "commit": commit, "main_commit": main, "ci": ci}


def migration_head(root):
    revisions, parents, chain = set(), set(), {}
    for path in (root / "backend/alembic/versions").glob("*.py"):
        values = {}
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                        values[target.id] = ast.literal_eval(node.value)
        revision, parent = values.get("revision"), values.get("down_revision")
        if (not isinstance(revision, str) or not re.fullmatch(r"[a-z0-9_]{1,128}", revision)
                or revision in revisions):
            raise ValueError("Migration revisions must be unique literal identifiers")
        if parent is not None and not isinstance(parent, str):
            raise ValueError("The release requires a single migration chain")
        revisions.add(revision)
        chain[revision] = parent
        if parent is not None:
            parents.add(parent)
    heads = revisions - parents
    if not revisions or not parents <= revisions or len(heads) != 1:
        raise ValueError("Expected one complete migration head")
    head = heads.pop()
    visited, current = set(), head
    while current is not None and current not in visited:
        visited.add(current)
        current = chain[current]
    if current is not None or visited != revisions:
        raise ValueError("Migration history contains a cycle or disconnected revisions")
    return head


def build(evidence, folder, run_id, attempt):
    identity(evidence["repository"], evidence["tag"], evidence["commit"])
    if run_id <= 0 or attempt <= 0:
        raise ValueError("Expected a positive workflow run identity")
    if output("git", "rev-parse", "HEAD") != evidence["commit"]:
        raise ValueError("Build checkout differs from the gated source commit")
    folder.mkdir(parents=True, exist_ok=False)
    record = {"schema_version": 1, "gate": evidence, "run_id": run_id, "attempt": attempt,
              "platform": "linux/amd64", "migration_head": migration_head(ROOT), "images": {}}
    for role in ROLES:
        local = f"migrationguard-release/{role}:build"
        args = ["docker", "build", "--platform", "linux/amd64", "--tag", local,
                "--iidfile", str(folder / f"{role}.iid"),
                "--label", f"org.opencontainers.image.revision={evidence['commit']}",
                "--label", f"org.opencontainers.image.version={evidence['tag']}",
                "--label", f"org.opencontainers.image.source=https://github.com/{evidence['repository']}"]
        if role == "backend":
            args += ["--target", "runtime", "backend"]
        else:
            args += ["--file", "frontend/Dockerfile", "--target", "web", "."]
        run(*args, cwd=ROOT)
        config = (folder / f"{role}.iid").read_text().strip()
        if not DIGEST.fullmatch(config):
            raise ValueError("Image build did not produce an immutable config digest")
        archive = folder / f"{role}.tar"
        run("docker", "image", "save", "--output", str(archive), local)
        record["images"][role] = {"config_digest": config, "archive": archive.name,
                                  "archive_sha256": sha256(archive)}
    (folder / "build.json").write_text(json.dumps(record, indent=2) + "\n")
    return record


def validate_build(record, folder, evidence, run_id, attempt):
    if (run_id <= 0 or attempt <= 0 or record.get("schema_version") != 1
            or record.get("run_id") != run_id
            or record.get("attempt") != attempt or record.get("platform") != "linux/amd64"
            or set(record.get("images", {})) != set(ROLES)):
        raise ValueError("Unexpected build artifact identity or image inventory")
    for key in ("repository", "tag", "commit"):
        if record["gate"][key] != evidence[key]:
            raise ValueError("Build artifact is not from this gated release")
    if record["migration_head"] != migration_head(ROOT):
        raise ValueError("Build migration head differs from the checked-out release")
    for role in ROLES:
        item = record["images"][role]
        archive = folder / f"{role}.tar"
        if (item["archive"] != archive.name or archive.is_symlink() or not archive.is_file()
                or not DIGEST.fullmatch(item["config_digest"])
                or sha256(archive) != item["archive_sha256"]):
            raise ValueError("Image archive identity or checksum differs")


def manifest(evidence, record, images, registry="ghcr.io"):
    namespace = f"{registry}/{evidence['repository'].lower()}"
    if set(images) != set(ROLES):
        raise ValueError("A deployable release must contain exactly backend and web")
    for role, value in images.items():
        prefix, separator, digest = value.partition("@")
        if prefix != f"{namespace}/{role}" or separator != "@" or not DIGEST.fullmatch(digest):
            raise ValueError("Deployment images must use the expected repositories by digest")
    return {"schema_version": 1, "repository": evidence["repository"],
            "tag": evidence["tag"], "commit": evidence["commit"], "ci": evidence["ci"],
            "build_run_id": record["run_id"], "build_attempt": record["attempt"],
            "platform": record["platform"], "migration_head": record["migration_head"],
            "created_at": datetime.now(UTC).isoformat(), "images": images}


def publish(evidence, folder, run_id, attempt, registry="ghcr.io"):
    # The loopback registry option exists for local end-to-end verification only.
    if registry != "ghcr.io" and not re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{3,4}", registry):
        raise ValueError("Expected GHCR or the local verification registry")
    record = json.loads((folder / "build.json").read_text())
    validate_build(record, folder, evidence, run_id, attempt)
    images = {}
    for role in ROLES:
        config = record["images"][role]["config_digest"]
        run("docker", "image", "load", "--input", str(folder / f"{role}.tar"))
        inspected = json.loads(output("docker", "image", "inspect", config))[0]
        labels = inspected["Config"].get("Labels") or {}
        if (inspected["Id"] != config or inspected["Os"] != "linux"
                or inspected["Architecture"] != "amd64"
                or labels.get("org.opencontainers.image.revision") != evidence["commit"]
                or labels.get("org.opencontainers.image.version") != evidence["tag"]
                or labels.get("org.opencontainers.image.source")
                != f"https://github.com/{evidence['repository']}"):
            raise ValueError("Loaded image identity or source labels differ")
        repository = f"{registry}/{evidence['repository'].lower()}/{role}"
        tagged = f"{repository}:run-{run_id}-{attempt}"
        run("docker", "image", "tag", config, tagged)
        run("docker", "image", "push", tagged)
        info = json.loads(output("docker", "image", "inspect", tagged))[0]
        matches = [ref for ref in info.get("RepoDigests", []) if ref.startswith(repository + "@")]
        if len(matches) != 1:
            raise ValueError("Registry did not confirm one immutable image digest")
        # Pulling by digest proves the manifest is available, without executing the image.
        run("docker", "image", "pull", matches[0])
        pulled = json.loads(output("docker", "image", "inspect", matches[0]))[0]
        if pulled["Id"] != config:
            raise ValueError("Published image config differs from the single build")
        images[role] = matches[0]
    result = manifest(evidence, record, images, registry)
    (folder / "deployment-manifest.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("gate", "build", "publish"))
    parser.add_argument("--repository", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--registry", default="ghcr.io")
    args = parser.parse_args()
    try:
        identity(args.repository, args.tag, args.commit)
        if args.command == "gate":
            args.evidence.write_text(json.dumps(gate(args.repository, args.tag, args.commit),
                                                indent=2) + "\n")
        else:
            evidence = json.loads(args.evidence.read_text())
            if any(evidence[key] != value for key, value in (
                ("repository", args.repository), ("tag", args.tag), ("commit", args.commit),
            )) or not args.folder or not args.run_id or not args.attempt:
                raise ValueError("Build/publish requires matching release and run identity")
            if args.command == "build":
                build(evidence, args.folder.resolve(), args.run_id, args.attempt)
            else:
                publish(evidence, args.folder.resolve(), args.run_id, args.attempt, args.registry)
        print(f"Release {args.command} completed")
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError):
        parser.exit(1, "Release verification failed; no release manifest may be promoted\n")


if __name__ == "__main__":
    main()
