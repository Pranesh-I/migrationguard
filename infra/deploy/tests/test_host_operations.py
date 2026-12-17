"""Every local alert has an owner, a runbook and a reproducible fault decision."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("fcntl", reason="Host operations run on Linux")
sys.path.insert(0, str(Path(__file__).parents[1]))
spec = importlib.util.spec_from_file_location(
    "operations", Path(__file__).parents[1] / "operations.py"
)
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)
METRICS = {key: 0 for key in ops.METRICS} | {"redis_healthy": True}
HTTP = {"submit_samples": 20, "submit_p95_ms": 499, "ingest_rejects": 0}


@pytest.mark.parametrize(
    "code,change",
    [
        ("signal_unavailable", {"metrics": {}}),
        ("api_latency", {"http": {**HTTP, "submit_p95_ms": 500}}),
        ("ingest_rejects", {"http": {**HTTP, "ingest_rejects": 1}}),
        ("missing_heartbeat", {"metrics": {**METRICS, "versions_without_heartbeat": 1}}),
        ("broker_unreachable", {"metrics": {**METRICS, "redis_healthy": False}}),
        ("queue_age", {"metrics": {**METRICS, "queue_oldest_seconds": 120}}),
        ("retry_rate", {"metrics": {**METRICS, "recent_jobs": 20, "retried_jobs": 4}}),
        ("expired_lease", {"metrics": {**METRICS, "expired_leases": 1}}),
        ("runner_wall", {"metrics": {**METRICS, "runner_wall_seconds": 61}}),
        ("github_publish_lag", {"metrics": {**METRICS, "github_publish_lag_seconds": 120}}),
        ("webhook_lag", {"metrics": {**METRICS, "webhook_lag_seconds": 120}}),
        ("host_health", {"host_healthy": False}),
        ("backup_age", {"backup_age": 86401}),
        ("retention_schedule", {"retention_healthy": False}),
    ],
)
def test_alert_fault_and_recovery_has_fixed_owner_and_diagnosis(code, change):
    args = {
        "metrics": METRICS,
        "http": HTTP,
        "host_healthy": True,
        "backup_age": 100,
        "retention_healthy": True,
    }
    assert ops.evaluate(**args) == []
    assert ops.evaluate(**(args | change)) == [code]
    opened = ops.report("staging", [code])
    assert opened["alerts"][0]["owner"] == ops.OWNER
    assert opened["alerts"][0]["runbook"].endswith("#" + ops.CATALOG[code])
    recovered = ops.report("staging", [], [code])
    assert recovered["status"] == "healthy" and recovered["recovered"] == [code]


def test_log_parser_is_bounded_and_never_returns_raw_input():
    lines = [
        "SECRET SQL password",
        'mg_operation {"category":"submit","status":202,"duration_ms":NaN}',
        'mg_operation {"category":"submit","status":202,"duration_ms":10,"secret":"bad"}',
    ]
    lines += [
        "mg_operation " + json.dumps({"category": "submit", "status": 202, "duration_ms": i})
        for i in range(1, 21)
    ]
    lines += ['mg_operation {"category":"ingest","status":422,"duration_ms":1}']
    summary = ops.http_summary(lines)
    assert summary["submit_p95_ms"] == 19 and summary["ingest_rejects"] == 1
    assert "SECRET" not in json.dumps(summary) and "password" not in json.dumps(summary)
    assert ops.http_summary(lines + ["irrelevant"] * 10000)["submit_samples"] == 0


def test_private_status_records_only_fixed_alert_vocabulary(tmp_path):
    tmp_path.chmod(0o700)
    path = tmp_path / "status.json"
    ops.atomic_status(path, ops.report("production", ["broker_unreachable"]))
    assert path.stat().st_mode & 0o077 == 0
    assert json.loads(path.read_text())["alerts"][0]["code"] == "broker_unreachable"


@pytest.mark.parametrize("invalid", [float("nan"), -1, "secret detail"])
def test_malformed_signal_fails_closed(invalid):
    assert ops.evaluate(
        {**METRICS, "queued": invalid},
        HTTP,
        host_healthy=True,
        backup_age=1,
        retention_healthy=True,
    ) == ["signal_unavailable"]


def test_runner_fault_emits_owner_and_safe_runbook(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location(
        "runner_monitor", Path(__file__).parents[1] / "monitor-host.py"
    )
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)
    monkeypatch.setattr(
        sys, "argv", ["monitor-host.py", "--role", "runner", "--environment", "staging"]
    )
    monkeypatch.setattr(monitor, "runner_checks", lambda: {"cleanup_recent_success": False})
    assert monitor.main() == 1
    value = json.loads(capsys.readouterr().out)
    assert value["alerts"][0]["code"] == "runner_health"
    assert value["alerts"][0]["owner"] == ops.OWNER
    assert value["alerts"][0]["runbook"].endswith("#runner")
