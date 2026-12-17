"""Local operator alert inbox: bounded aggregates, fixed owners and private state."""

import argparse
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backup import protected, verified_receipt  # noqa: E402
from cryptography.hazmat.primitives import serialization

OWNER = "Pranesh-I (platform operator)"
CATALOG = {
    "signal_unavailable": "diagnosis",
    "api_latency": "api",
    "ingest_rejects": "telemetry",
    "missing_heartbeat": "telemetry",
    "broker_unreachable": "broker",
    "queue_age": "broker",
    "retry_rate": "jobs",
    "expired_lease": "runner",
    "runner_wall": "runner",
    "github_publish_lag": "github",
    "webhook_lag": "webhook",
    "host_health": "host",
    "backup_age": "recovery",
    "retention_schedule": "retention",
    "runner_health": "runner",
}
METRICS = {
    "queue_oldest_seconds",
    "queued",
    "recent_jobs",
    "retried_jobs",
    "expired_leases",
    "runner_wall_seconds",
    "github_publish_lag_seconds",
    "webhook_lag_seconds",
    "versions_without_heartbeat",
    "redis_healthy",
}


def http_summary(lines):
    samples = []
    rejects = requests = 0
    for line in lines[-10000:]:
        if "mg_operation " not in line:
            continue
        try:
            value = json.loads(line.split("mg_operation ", 1)[1])
            if set(value) not in ({"category", "status", "duration_ms"},
                                 {"category", "status", "duration_ms", "request_id"}):
                continue
            duration = value["duration_ms"]
            if (
                not isinstance(duration, (int, float))
                or not math.isfinite(duration)
                or duration < 0
            ):
                continue
            if type(value["status"]) is not int or not 100 <= value["status"] <= 599:
                continue
            requests += 1
            if value["category"] == "submit" and value["status"] == 202:
                samples.append(duration)
            if value["category"] == "ingest" and value["status"] >= 400:
                rejects += 1
        except (ValueError, TypeError):
            continue
    samples.sort()
    return {
        "requests": requests,
        "submit_samples": len(samples),
        "ingest_rejects": rejects,
        "submit_p95_ms": samples[math.ceil(len(samples) * 0.95) - 1] if samples else None,
    }


def evaluate(metrics, http, *, host_healthy, backup_age, retention_healthy):
    failed = set()
    valid = (
        set(metrics) == METRICS
        and type(metrics.get("redis_healthy")) is bool
        and all(
            isinstance(v, (int, float)) and math.isfinite(v) and v >= 0
            for k, v in metrics.items()
            if k != "redis_healthy"
        )
    )
    if not valid:
        failed.add("signal_unavailable")
    else:
        if not metrics["redis_healthy"]:
            failed.add("broker_unreachable")
        if metrics["queue_oldest_seconds"] >= 120:
            failed.add("queue_age")
        if metrics["recent_jobs"] >= 20 and metrics["retried_jobs"] / metrics["recent_jobs"] >= 0.2:
            failed.add("retry_rate")
        for field, code, threshold in (
            ("expired_leases", "expired_lease", 0),
            ("runner_wall_seconds", "runner_wall", 60),
            ("versions_without_heartbeat", "missing_heartbeat", 0),
        ):
            if metrics[field] > threshold:
                failed.add(code)
        for field, code in (
            ("github_publish_lag_seconds", "github_publish_lag"),
            ("webhook_lag_seconds", "webhook_lag"),
        ):
            if metrics[field] >= 120:
                failed.add(code)
    if http["submit_samples"] >= 20 and http["submit_p95_ms"] >= 500:
        failed.add("api_latency")
    if http["ingest_rejects"]:
        failed.add("ingest_rejects")
    if not host_healthy:
        failed.add("host_health")
    if backup_age is None or not math.isfinite(backup_age) or not 0 <= backup_age <= 86400:
        failed.add("backup_age")
    if not retention_healthy:
        failed.add("retention_schedule")
    return sorted(failed)


def report(environment, codes, previous=()):
    return {
        "environment": environment,
        "at": datetime.now(UTC).isoformat(),
        "status": "attention" if codes else "healthy",
        "owner": OWNER,
        "alerts": [
            {"code": code, "owner": OWNER, "runbook": "docs/runbooks/incidents.md#" + CATALOG[code]}
            for code in sorted(codes)
        ],
        "recovered": sorted(set(previous) - set(codes)),
    }


def execute(*args):
    result = subprocess.run(args, capture_output=True, timeout=20, check=False)
    if result.returncode:
        raise ValueError("Operational probe unavailable")
    return result.stdout + (result.stderr if args[:2] == ("docker", "logs") else b"")


def backup_age(repository, public_key, environment):
    key = serialization.load_pem_public_key(protected(public_key, secret=False).read_bytes())
    times = []
    for folder in sorted(protected(repository, directory=True).iterdir(), reverse=True)[:1000]:
        if folder.is_symlink() or not folder.name.startswith("mg-" + environment + "-"):
            continue
        try:
            payload = verified_receipt(folder, key, verify_ciphertext=False)
            if payload["environment"] == environment:
                times.append(datetime.fromisoformat(payload["snapshot_at"]))
                break
        except (ValueError, OSError):
            continue
    return (datetime.now(UTC) - max(times)).total_seconds() if times else None


def atomic_status(path, value):
    protected(path.parent, directory=True)
    descriptor, name = tempfile.mkstemp(prefix=".status-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=("staging", "production"), required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    if os.geteuid() != 0 or root != Path("/opt/migrationguard"):
        parser.error("Use the cleared platform administrator and protected checkout")
    os.umask(0o077)
    if Path("/etc/migrationguard/environment").read_text().strip() != args.environment:
        parser.error("Environment does not match this host")
    metrics, http, health, age, retention = {}, http_summary([]), False, None, False
    try:
        metrics = json.loads(
            execute(
                "docker",
                "exec",
                f"mg-{args.environment}-api-1",
                "python",
                "-m",
                "app.jobs.operational_status",
            )
        )
        logs = (
            execute(
                "docker", "logs", "--since", "5m", "--tail", "10000", f"mg-{args.environment}-api-1"
            )
            .decode()
            .splitlines()
        )
        http = http_summary(logs)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        metrics = {}
    try:
        spec = importlib.util.spec_from_file_location(
            "host_monitor", root / "infra/deploy/monitor-host.py"
        )
        monitor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(monitor)
        health = all(
            monitor.platform_checks(
                "mg-" + args.environment,
                f"https://{args.environment}.migrationguard.test",
                "/etc/migrationguard/tls/server.crt",
            ).values()
        )
    except (ValueError, OSError, subprocess.TimeoutExpired):
        pass
    try:
        age = backup_age(
            Path("/var/backups/migrationguard"),
            Path("/etc/migrationguard/backup-signing.pub"),
            args.environment,
        )
    except Exception:
        pass  # Signature/permission/configuration failure is a missing valid recovery point.
    try:
        execute("systemctl", "is-active", "--quiet", "migrationguard-retention.timer")
        last = (
            execute(
                "systemctl",
                "show",
                "migrationguard-retention.service",
                "--property=Result",
                "--value",
            )
            .decode()
            .strip()
        )
        stamp = (
            execute(
                "systemctl",
                "show",
                "migrationguard-retention.service",
                "--property=ExecMainExitTimestampMonotonic",
                "--value",
            )
            .decode()
            .strip()
        )
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        retention = (
            last == "success"
            and 0 < int(stamp) / 1e6 <= uptime
            and uptime - int(stamp) / 1e6 < 90000
        )
    except (ValueError, OSError, subprocess.TimeoutExpired):
        pass
    directory = Path("/var/lib/migrationguard/operations")
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "status.json"
    previous = []
    if path.exists():
        previous = [item["code"] for item in json.loads(protected(path).read_text())["alerts"]]
    value = report(
        args.environment,
        evaluate(metrics, http, host_healthy=health, backup_age=age, retention_healthy=retention),
        previous,
    )
    value["http_window"] = http
    atomic_status(path, value)
    print(json.dumps(value))
    return 0 if value["status"] == "healthy" else 1


if __name__ == "__main__":
    raise SystemExit(main())
