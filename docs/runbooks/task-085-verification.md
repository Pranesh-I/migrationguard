# Task 085 verification

Verified 17 December 2026 on the isolated MigrationGuard Ubuntu rootless runner, using disposable PostgreSQL and Redis containers and temporary user systemd units. The staging and production hosts were outside the drill scope.

| Check | Measured result |
| --- | --- |
| Platform, release, backend contract, integration and GitHub regression suites | 385 passed, 2 administrator-only checks skipped |
| Retention timer | Deleted an expired audit row in a single bounded run |
| Content retention | Expired SQL and detailed evidence while preserving hashes, identity and summary verdict. Active jobs, pending publications and project locks protected content |
| Tenant and owner authorization | Foreign tenant lookup denied and runtime expiry attempt rejected |
| Analysis intake control | Paused submission returned HTTP 503 without changing stored work. Submission succeeded after resuming |
| Redis interruption | Operational probe detected the stopped broker and recovered after restart |
| Disposable runner cleanup timer | Removed the expired guest, retained live and foreign guests |
| Systemd unit syntax | All generated operations and retention units verified |
| Owner and runbook mapping | All 15 alert codes have fixed owner Pranesh-I and a tested diagnosis mapping |

The fault/recovery decision tests exercise signal availability, submission p95, ingestion rejects, missing heartbeat, broker state, queue age, retry rate, expired lease, runner wall time, GitHub publish lag, webhook lag, host health, backup age, retention schedule and runner health. The Redis and timer drills execute against real services. Existing task 076 performance and task 083 recovery measurements remain the recorded operational baselines. See [performance](performance.md) and [backup verification](task-083-verification.md).

The two skipped tests require the actual cleared platform administrator. Platform timer activation and ongoing alert observation occur through the approved deployment procedure described in [incident response](incidents.md). The drill verified local monitoring and did not configure external notification delivery.

Repeat on the isolated rootless runner with Python 3.12, the locked backend test dependencies, and the approved pinned fixture images:

```sh
python infra/deploy/verify-operations.py --workspace "$HOME/.migrationguard-085/recheck"
```

The harness records its test log and verification JSON in an owner-private workspace and removes its disposable units and owned containers. See [incident response](incidents.md) for activation, diagnosis, retention, and recovery procedures.
