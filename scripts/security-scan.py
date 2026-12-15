"""Run pinned, read-only scanners with JSON evidence and a reviewed-finding gate."""

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_dependencies(report):
    results = report.get("Results", [])
    for kind, minimum in (("pip", 2), ("npm", 1)):
        packages = [item for item in results if item.get("Type") == kind and item.get("Packages")]
        if len(packages) < minimum:
            raise ValueError("Dependency scan must include both Python locks and the npm lockfile")


def reviewed(finding, exceptions):
    for entry in exceptions:
        if all(entry.get(key) == finding[key] for key in ("target", "id", "package", "version")):
            if not entry.get("reason") or not entry.get("owner"):
                raise ValueError("Reviewed findings require a reason and owner")
            if date.fromisoformat(entry["expires"]) < datetime.now(UTC).date():
                raise ValueError("A security finding review has expired")
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / ".security-results")
    parser.add_argument("--build-ca", type=Path)
    parser.add_argument("--skip-build", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    cache = output / "cache"
    cache.mkdir(exist_ok=True)
    inputs = output / "inputs"
    inputs.mkdir(exist_ok=True)
    locks = {}
    for source, target in (
        ("backend/requirements.lock", "runtime/requirements.txt"),
        ("backend/requirements-dev.lock", "development/requirements.txt"),
        ("frontend/package-lock.json", "frontend/package-lock.json"),
        ("frontend/package.json", "frontend/package.json"),
    ):
        destination = inputs / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((ROOT / source).read_bytes())
        locks[source] = digest(ROOT / source)
    config = json.loads((ROOT / "scripts/security-tools.json").read_text())
    for reference in config.values():
        if "@sha256:" not in reference or len(reference.rsplit(":", 1)[1]) != 64:
            raise ValueError("Scanner images must be pinned by immutable SHA256 digest")
    ca = []
    build_ca = []
    if args.build_ca:
        ca = ["--mount",
              f"type=bind,source={args.build_ca.resolve()},target=/build-ca.pem,readonly",
              "-e", "SSL_CERT_FILE=/build-ca.pem"]
        build_ca = ["--secret", f"id=build_ca,src={args.build_ca.resolve()}"]
    common = ["docker", "run", "--rm", *ca,
              "--mount", f"type=bind,source={cache},target=/cache",
              "--mount", f"type=bind,source={output},target=/reports"]
    trivy = [*common, config["trivy"], "--cache-dir", "/cache", "--timeout", "15m",
             "--quiet"]
    run([*trivy, "image", "--download-db-only"])
    run([*common, "--mount", f"type=bind,source={inputs},target=/inputs,readonly",
         config["trivy"], "--cache-dir", "/cache", "--timeout", "15m", "--quiet", "fs",
         "--skip-db-update", "--include-dev-deps", "--scanners", "vuln", "--format", "json",
         "--list-all-pkgs", "--output", "/reports/dependencies.json", "/inputs"])
    dependency_report = json.loads((output / "dependencies.json").read_text())
    validate_dependencies(dependency_report)
    specs = (
        ("backend", ["--target", "runtime", *build_ca, "backend"]),
        ("web", ["-f", "frontend/Dockerfile", *build_ca, "."]),
        ("guest", [*build_ca, "tools/runner_controller/guest"]),
    )
    images = {}
    for name, options in specs:
        tag = f"migrationguard/{name}:security"
        if not args.skip_build:
            run(["docker", "build", "-t", tag, *options], cwd=ROOT)
        image = json.loads(subprocess.check_output(["docker", "image", "inspect", tag]))[0]
        images[name] = image["Id"]
        archive = output / f"{name}.tar"
        try:
            run(["docker", "save", "-o", str(archive), tag])
            run([*trivy, "image", "--skip-db-update", "--scanners", "vuln", "--format", "json",
                 "--output", f"/reports/{name}.json", "--input", f"/reports/{name}.tar"])
        finally:
            archive.unlink(missing_ok=True)
    # Git history needs only .git; keep local environment files outside the mount.
    leaks = subprocess.run([
        *common, "--mount", f"type=bind,source={ROOT / '.git'},target=/source/.git,readonly",
        config["gitleaks"], "git", "--no-banner", "--redact=100",
        "--report-format", "json", "--report-path", "/reports/secrets.json", "/source",
    ])
    if leaks.returncode not in (0, 1):
        raise RuntimeError("Secret scanner failed to complete")
    exceptions = json.loads((ROOT / "docs/security-reviewed-findings.json").read_text())
    findings = []
    for target in ("dependencies", "backend", "web", "guest"):
        report = json.loads((output / f"{target}.json").read_text())
        if not report.get("Results"):
            raise ValueError(f"Scanner returned no package results for {target}")
        for result in report.get("Results", []):
            for vuln in result.get("Vulnerabilities") or []:
                finding = {
                    "target": target, "id": vuln["VulnerabilityID"],
                    "package": vuln["PkgName"], "version": vuln["InstalledVersion"],
                    "severity": vuln["Severity"], "fixed_version": vuln.get("FixedVersion", ""),
                }
                finding["reviewed"] = reviewed(finding, exceptions)
                findings.append(finding)
    blocking = [v for v in findings if v["severity"] in ("HIGH", "CRITICAL") and not v["reviewed"]]
    secrets = json.loads((output / "secrets.json").read_text()) or []
    if leaks.returncode == 1 and not secrets:
        raise ValueError("Secret scanner failed without a finding report")
    metadata = cache / "db/metadata.json"
    summary = {
        "measured_at": datetime.now(UTC).isoformat(), "tools": config, "locks": locks,
        "images": images, "database_metadata": json.loads(metadata.read_text()),
        "review_file_sha256": digest(ROOT / "docs/security-reviewed-findings.json"),
        "database_sha256": digest(cache / "db/trivy.db"),
        "findings": sorted(findings, key=lambda f: (f["target"], f["id"], f["package"])),
        "blocking_vulnerabilities": len(blocking), "secret_findings": len(secrets),
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Security gate: {len(blocking)} unreviewed HIGH/CRITICAL, {len(secrets)} secrets")
    raise SystemExit(1 if blocking or secrets else 0)


if __name__ == "__main__":
    main()
