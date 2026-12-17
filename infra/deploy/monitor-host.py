"""Emit bounded operational status without container environments or raw errors."""

import argparse
import json
import shutil
import subprocess
from pathlib import Path
from urllib.request import urlopen

PLATFORM_SERVICES = {"api", "web", "worker", "dispatcher", "redis", "platform-db"}


def command(*args):
    return subprocess.run(args, capture_output=True, timeout=10, check=False)


def platform_checks(project, origin, certificate):
    checks = {}
    try:
        with urlopen(origin + "/readyz", timeout=4) as response:
            body = json.loads(response.read(4096))
        checks["https_dependencies"] = body.get("status") == "ready" and all(
            body.get("checks", {}).get(key) is True for key in ("postgresql", "redis")
        )
    except (OSError, ValueError):
        checks["https_dependencies"] = False
    result = command(
        "docker",
        "ps",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--format",
        '{{.Label "com.docker.compose.service"}}',
    )
    checks["platform_services"] = result.returncode == 0 and PLATFORM_SERVICES <= set(
        result.stdout.decode().splitlines(),
    )
    checks["tls_valid_for_seven_days"] = (
        command(
            "openssl",
            "x509",
            "-checkend",
            "604800",
            "-noout",
            "-in",
            certificate,
        ).returncode
        == 0
    )
    checks["edge_firewall"] = (
        command(
            "systemctl",
            "is-active",
            "--quiet",
            "migrationguard-edge.service",
        ).returncode
        == 0
    )
    return checks


def runner_checks():
    checks = {}
    for service in (
        "docker.service",
        "migrationguard-runner.service",
        "migrationguard-runner-cleanup.timer",
    ):
        checks[service] = (
            command("systemctl", "--user", "is-active", "--quiet", service).returncode == 0
        )
    result = command("docker", "info", "--format", "{{json .SecurityOptions}}")
    checks["rootless_engine"] = result.returncode == 0 and "name=rootless" in json.loads(
        result.stdout or b"[]",
    )
    last = command(
        "systemctl",
        "--user",
        "show",
        "migrationguard-runner-cleanup.service",
        "--property=Result",
        "--value",
    )
    stamp = command(
        "systemctl",
        "--user",
        "show",
        "migrationguard-runner-cleanup.service",
        "--property=ExecMainExitTimestampMonotonic",
        "--value",
    )
    uptime = float(Path("/proc/uptime").read_text().split()[0])
    completed = int(stamp.stdout.strip() or b"0") / 1e6
    checks["cleanup_recent_success"] = (
        last.returncode == stamp.returncode == 0
        and last.stdout.strip() == b"success"
        and 0 < completed <= uptime
        and uptime - completed < 90
    )
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("platform", "runner"), required=True)
    parser.add_argument("--environment", choices=("staging", "production"), required=True)
    parser.add_argument("--project")
    parser.add_argument("--origin")
    parser.add_argument("--certificate")
    args = parser.parse_args()
    if args.role == "platform" and not all((args.project, args.origin, args.certificate)):
        parser.error("Platform checks require project, HTTPS origin and certificate")
    try:
        checks = (
            platform_checks(args.project, args.origin, args.certificate)
            if (args.role == "platform")
            else runner_checks()
        )
        disk = shutil.disk_usage("/")
        checks["disk_space"] = disk.free >= max(1024**3, disk.total * 0.15)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        checks = {"monitor_completed": False}
    healthy = all(checks.values())
    print(
        json.dumps(
            {
                "environment": args.environment,
                "role": args.role,
                "status": "healthy" if healthy else "attention",
                "checks": checks,
                "owner": "Pranesh-I (platform operator)",
                "alerts": []
                if healthy
                else [
                    {
                        "code": "runner_health" if args.role == "runner" else "host_health",
                        "owner": "Pranesh-I (platform operator)",
                        "runbook": "docs/runbooks/incidents.md#"
                        + ("runner" if args.role == "runner" else "host"),
                    }
                ],
            }
        )
    )
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
