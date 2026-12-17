# Incident response and retention

The platform operator (Pranesh-I) owns every alert. Review staging and production independently. Record the environment, UTC opening time, fixed alert code, impact and affected request/job IDs in the private incident log, plus the diagnosis, action and recovery time. Avoid credentials, SQL, raw webhook bodies and tenant payloads in incident notes. Keep the incident open until the affected workflow succeeds and the signal recovers.

## Diagnosis

The private platform inbox is `/var/lib/migrationguard/operations/status.json`, refreshed every minute. Read it as the platform administrator and check the corresponding journal. A missing signal is an incident. Runner health comes from the runner monitor journal under its own account. These are local owner-operated alerts.

```sh
sudo systemctl list-timers migrationguard-operations.timer migrationguard-retention.timer
sudo journalctl -u migrationguard-operations.service --since '15 minutes ago'
sudo cat /var/lib/migrationguard/operations/status.json
```

On a cleared host with the reviewed release, prepare the operations units with `sudo /opt/migrationguard/.venv/bin/python /opt/migrationguard/infra/deploy/install-operations.py`. Use `--enable` during the approved maintenance window. Validate the first monitoring and retention service outcomes. The runner cleanup timer runs every 30 seconds using the established [runner runbook](runner.md). Consult [task 080 verification](task-080-verification.md) for the host monitor and [performance](performance.md) for hardware and workload measurements.

## API

`api_latency` opens when at least 20 successful submission samples in five minutes have p95 at or above 500 ms. Compare request IDs and timestamps with the database and dispatcher health. Check CPU/memory, locks, bounded request logs and the documented staging workload. Existing accepted jobs may still finish. Close after the same workload returns below the target.

## Telemetry

`ingest_rejects` opens on any rejected ingestion in the window. Use request IDs and status codes to distinguish auth/rate limits, schema rejection and delayed observations. `missing_heartbeat` opens when an active deployed version has no heartbeat in the previous 24 hours. Check collector connectivity, deployment mapping and token scope with the customer's authorized operator. Confirm fresh heartbeat coverage before closing. Missing telemetry can cause UNKNOWN/REVIEW assessments.

## Broker

`broker_unreachable` opens on a failed Redis probe. `queue_age` opens when oldest queued work reaches 120 seconds. Check the broker, platform database, dispatcher and worker using [queue diagnosis](queue.md). The PostgreSQL outbox remains durable. If pending work exceeds measured capacity, the administrator records the reason, environment, UTC time and responsible operator in the private incident log and sets `ANALYSIS_INTAKE_PAUSED=true` in protected platform configuration. Recreate the API from the reviewed release. Apply the same setting to any separately deployed GitHub reconciler and recreate it. Existing jobs and publication can drain. New analysis submissions and reruns return HTTP 503 with a retry hint, and GitHub work defers durably. Record configuration and service recreation in the incident log. Confirm the setting in the service configuration without printing the complete environment. Recover Redis, allow reconciliation, and confirm oldest queue age, then set the flag false and recreate the affected services. Repeat a normal submission and confirm its result.

## Jobs

`retry_rate` opens when at least 20 recent jobs include 20% or more retries. Check the sanitized error code, lease and outbox state using [queue diagnosis](queue.md). Verify the original job before choosing an authorized rerun. Preserve evidence and avoid duplicate manual publishing.

## Runner

`expired_lease`, `runner_wall` and `runner_health` cover expired running leases, wall time above 60 seconds, or a failed runner health/cleanup check. On the runner, inspect the rootless daemon and controller service. Stop the controller to halt new leases and use the normal bounded cleanup service for positively owned expired guests. Keep active or foreign containers. Rotate the runner credential with the private store procedure if compromise is suspected. Restart only after cleanup and readiness pass. Re-run affected work using the authorized job workflow and confirm report completion. See [runner](runner.md) and [environment operations](environment-ops.md).

## GitHub

`github_publish_lag` opens after an eligible check publication has been pending for at least 120 seconds. Inspect the sanitized outbox state and installation/check identifiers. Verify App installation access and GitHub availability. Durable publication retries and current-head fencing preserve the pending result. See the [GitHub failure matrix](github.md). Confirm the current head has the intended check result.

## Webhook

`webhook_lag` opens after a delivery has been pending for at least 120 seconds. Check signature rejection counts, installation mapping, reconciler liveness and upstream access. Keep original delivery identifiers and pending outbox entries. Confirm a controlled delivery processes once, and the current revision publishes a result.

## Host

`host_health` covers the protected platform monitor checks. Review the host journal, disk space, TLS readiness, firewall and service health with [environment operations](environment-ops.md). Escalate suspected credential exposure to the platform operator. Use the documented coordinated [rotation](environment-ops.md) procedure for the affected credential, validate the new authenticated workflow, then revoke the old credential. Document the time, identity class and verification, never secret contents.

## Recovery

`backup_age` opens if a valid signed backup is absent or more than 24 hours old. Check timer, signed receipt, independent off-host copy and storage. Follow [backup and restore](backup.md) to recover within the one-hour target. Use [deployment rollback](deploy.md) for compatible image recovery. Record measured recovery duration and snapshot age.

## Retention

`retention_schedule` opens when the timer is inactive, failed or has no recent successful execution. The daily timer runs at 03:00 UTC with up to 10 minutes of jitter. Use the migration role and private connection configuration. Preview counts before an exceptional manual run, then use a bounded batch. Inspect aggregate results and watch for an accumulating backlog.

| Content | Retention |
| --- | --- |
| Observation and coverage buckets | 30 days |
| Telemetry batch receipts | 7 days |
| Raw migrations and frozen analysis evidence | 90 days |
| Detailed reports and audit events | 180 days |

SQL and evidence are expired through privileged retention markers. Active jobs and pending publications protect the project. Report summaries, hashes and job history persist, while expired detail endpoints return HTTP 410 and exact rerun returns HTTP 409. Normal tenant access checks still apply. Export an authorized report or migration through its existing scoped API before expiry and store it according to the organization's retention requirements. Requests for exceptional deletion or export go to the platform and organization owners, recording scope and approval. Backup copies follow their own documented encrypted retention schedule. See [backup](backup.md).

```sh
sudo bash /opt/migrationguard/infra/deploy/compose-host.sh staging run --rm -T --no-deps migrate python -m app.jobs.retention --batch 100
sudo bash /opt/migrationguard/infra/deploy/compose-host.sh staging run --rm -T --no-deps migrate python -m app.jobs.retention --apply --batch 100
```

Use the corresponding environment on production. The preview is read-only, and the apply operation uses bounded transactions and skips locked projects. Confirm the timer returns to successful status.
