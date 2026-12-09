# Analysis queue runbook

## Start and inspect the queue

Run these from the repository root with the local configuration in place. On a fresh checkout, create it with `python scripts/dev_env.py`.

```powershell
docker compose up -d --wait platform-db redis
docker compose run --rm --build migrate
docker compose up -d --build --wait web worker dispatcher
docker compose ps web worker dispatcher platform-db redis
docker compose logs --tail 100 worker dispatcher
```

Start the dispatcher after migration. Targeting `dispatcher` enables its Compose profile. For an unscoped startup, use `docker compose --profile jobs up -d` after migrating. The worker and dispatcher use the private platform network.

| Setting | Default |
| --- | --- |
| Processes | One dispatcher container and one Celery worker container with two prefork processes |
| Dispatcher and reconciler | Publish roughly every second, reconcile every 30 seconds, up to 32 events per publish pass |
| Outbox publishing | 30-second publish lease and broker failure delays of 5, 10, 20, 40, then up to 60 seconds |
| Worker | 90-second renewable job lease, prefetch multiplier of one, and late acknowledgement |
| Task segment | Soft timeout of 50 seconds, hard timeout of 60 seconds, and a 75-second worker shutdown grace period |
| Redis visibility | 180 seconds for an unacknowledged message. This exceeds the task segment limit |
| Queued recovery | Republish stale queued jobs after three minutes without a pending or recently sent outbox event |
| Worker retries | Four total attempts, with delays of 5, 15, and 45 seconds after retryable failures |

PostgreSQL holds job status, immutable input snapshots, worker leases, outbox events, and reports. Redis holds delivery messages containing job IDs. The local Redis service has persistence disabled. After a broker restart, the dispatcher uses the PostgreSQL outbox and reconciler to recover queued work. Duplicate delivery is expected. A current worker lease fences the final report write, and PostgreSQL enforces one report per job.

## Inspect the backlog and diagnose a stalled job

```powershell
docker compose exec -T redis redis-cli ping
docker compose exec -T redis redis-cli LLEN migrationguard:jobs:migrationguard.analysis
docker compose exec -T worker celery -A app.jobs.celery_app:celery_app inspect active --timeout=5
docker compose logs --since 10m worker dispatcher redis
```

Redis queue length covers messages waiting in the default queue. Use PostgreSQL for the number and age of jobs, delayed retries, leases, and durable outbox events. Run this read-only query from PowerShell. Add `-p <project>` after `docker compose` when using a named stack.

```powershell
@'
BEGIN READ ONLY;

SELECT state, phase, COUNT(*) AS jobs, MIN(updated_at) AS oldest_update
FROM analysis_jobs
GROUP BY state, phase
ORDER BY state, phase;

SELECT j.id, j.state, j.phase, j.attempt, j.updated_at, j.lease_expires_at,
       j.error_code, r.id AS report_id
FROM analysis_jobs j
LEFT JOIN analysis_reports r ON r.job_id = j.id
WHERE j.state IN ('QUEUED', 'RUNNING', 'FAILED')
ORDER BY j.updated_at, j.id
LIMIT 20;

SELECT o.job_id, o.sequence, o.available_at, o.lease_expires_at,
       o.dispatch_attempts, o.sent_at
FROM outbox_events o
JOIN analysis_jobs j ON j.id = o.job_id
WHERE j.state IN ('QUEUED', 'RUNNING')
  AND o.kind IN ('ANALYSIS_QUEUED', 'ANALYSIS_CONTINUATION')
ORDER BY o.available_at, o.id
LIMIT 30;

COMMIT;
'@ | docker compose exec -T platform-db sh -c 'export PGPASSWORD=$PLATFORM_RUNTIME_PASSWORD; exec psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -U migrationguard_runtime -d migrationguard'
```

| Observation | Operator action |
| --- | --- |
| Queued job with a future `available_at` | Wait for the scheduled retry and check dispatcher logs for broker failures. |
| Queued job with a due unsent event | Check that the dispatcher is running, that Redis responds, and that publish errors clear after recovery. |
| Queued job with a sent event and an empty queue | Check worker logs and wait for the stale-queue threshold plus a reconciliation pass. Look for `analysis_reconcile` with `republished` above zero. |
| Running job with an expired lease | Wait for the next reconciliation pass and look for `requeued` or `failed`. PostgreSQL rejects completion from the expired attempt. |
| Failed job | Read the job's sanitized `error_code`. Resolve the underlying condition before requesting a rerun. |

If only the dispatcher or worker was stopped, start it with `docker compose up -d worker dispatcher` after Redis and PostgreSQL are healthy. Use the job status API and the report link to confirm recovery.

## Rerun a job

An admin or developer can rerun a completed or failed job. The API returns HTTP 202 and a new job ID. The rerun uses the original frozen inputs and records the source job in the audit history. Submit the migration as a new analysis to capture a newer baseline or fresh evidence.

Use a signed-in session (`$session`) and set `$origin` and `$jobId` for your stack. The drill below shows how to create a session.

```powershell
$csrf = Invoke-RestMethod "$origin/api/v1/auth/csrf" -WebSession $session
$headers = @{ Origin = $origin; "X-CSRF-Token" = $csrf.csrf_token }
$queued = Invoke-RestMethod "$origin/api/v1/jobs/$jobId/rerun" -Method Post -WebSession $session -Headers $headers
Invoke-RestMethod "$origin$($queued.status_url)" -WebSession $session
```

## Outage drill in a disposable stack

Start a separate Compose project from the repository root after generating the local `.env`. Use PowerShell 7. The example uses port 18047 and the default local Redis broker.

```powershell
$env:WEB_PORT = '18047'
$env:APP_ORIGIN = 'http://localhost:18047'
$env:CELERY_BROKER_URL = 'redis://redis:6379/0'
docker compose -p queue-drill up -d --wait platform-db redis
docker compose -p queue-drill run --rm --build migrate
docker compose -p queue-drill up -d --build --wait web worker dispatcher
```

Create a synthetic migration and get a CSRF token while Redis is healthy. Keep this PowerShell session for the remaining commands.

```powershell
$origin = 'http://localhost:18047'
$api = "$origin/api/v1"
$tag = [guid]::NewGuid().ToString('N')
$org = "queue-$tag"
$csrf = Invoke-RestMethod "$api/auth/csrf" -SessionVariable session
$headers = @{ Origin = $origin; "X-CSRF-Token" = $csrf.csrf_token }
function Invoke-DrillPost($Path, $Body) {
    Invoke-RestMethod "$api$Path" -Method Post -WebSession $session -Headers $headers `
        -ContentType 'application/json' -Body (ConvertTo-Json -InputObject $Body -Depth 12)
}
Invoke-DrillPost '/auth/register' @{
    email = "$org@example.test"; password = "queue-drill-$tag"; org_slug = $org
} | Out-Null
$csrf = Invoke-RestMethod "$api/auth/csrf" -WebSession $session
$headers["X-CSRF-Token"] = $csrf.csrf_token
$project = Invoke-DrillPost "/orgs/$org/projects" @{ slug = 'queue-drill' }
$environment = Invoke-DrillPost "/projects/$($project.id)/environments" @{
    name = 'Queue drill'; target_key = 'drill'; allowed_schemas = @('public')
}
$environmentPath = "/environments/$($environment.id)"
$snapshot = Invoke-DrillPost "$environmentPath/snapshots" @{
    manifest_version = 1; postgres_major = 16; unsupported_features = @()
    schemas = @(@{ name = 'public'; tables = @() })
}
Invoke-DrillPost "$environmentPath/baseline" @{ snapshot_id = $snapshot.id } | Out-Null
$migration = Invoke-DrillPost "$environmentPath/migrations" @{
    files = @(@{ path = 'example.sql'; sql = 'CREATE TABLE public.example (id integer);' })
}
$submitPath = "/migrations/$($migration.id)/analyses"
```

1. Stop the worker and submit a job. Repeat the Redis queue length command until it returns at least one. This confirms Redis accepted a delivery while the durable job remains queued.

   ```powershell
   docker compose -p queue-drill stop worker
   $lost = Invoke-DrillPost $submitPath @{}
   docker compose -p queue-drill exec -T redis redis-cli LLEN migrationguard:jobs:migrationguard.analysis
   ```

2. Stop Redis and submit a second job using the existing session and CSRF token. Check both status URLs. Both should be queued. The dispatcher logs should show a broker failure for the second submission.

   ```powershell
   docker compose -p queue-drill stop redis
   $unsent = Invoke-DrillPost $submitPath @{}
   Invoke-RestMethod "$origin$($lost.status_url)" -WebSession $session
   Invoke-RestMethod "$origin$($unsent.status_url)" -WebSession $session
   docker compose -p queue-drill logs --tail 30 dispatcher
   ```

3. Start Redis and the worker, then poll the status URLs. Use the dispatcher log and PostgreSQL outbox timestamps to distinguish fresh publishes from the lost delivery. The second job can recover on its next publish retry. Allow up to five minutes for the first job to be republished and completed.

   ```powershell
   docker compose -p queue-drill up -d --wait redis
   docker compose -p queue-drill start worker
   $deadline = (Get-Date).AddMinutes(5)
   do {
       $first = Invoke-RestMethod "$origin$($lost.status_url)" -WebSession $session
       $second = Invoke-RestMethod "$origin$($unsent.status_url)" -WebSession $session
       if ($first.state -eq 'FAILED' -or $second.state -eq 'FAILED') {
           throw "Drill failed. Inspect the job error codes and service logs."
       }
       if ($first.state -eq 'COMPLETED' -and $second.state -eq 'COMPLETED') { break }
       Start-Sleep -Seconds 5
   } while ((Get-Date) -lt $deadline)
   if (-not $first.report_id -or -not $second.report_id) { throw "Missing a recovered report" }
   $first
   $second
   Invoke-RestMethod "$api$environmentPath/reports" -WebSession $session
   docker compose -p queue-drill logs --tail 100 dispatcher worker
   ```

4. Confirm there are two reports, one for each original job ID, and look for `republished=1` in dispatcher logs. Explain why stopping Redis did not erase the queued jobs, and which durable record let the dispatcher retry each delivery. For a rerun check, set `$jobId = $first.job_id` and follow the rerun procedure above.

Stop the drill stack with `docker compose -p queue-drill --profile jobs down`. Its PostgreSQL volume preserves the evidence for later review.

## Rehearsal continuation

An eligible job enters the `rehearsal` phase once its static result and sandbox request commit. The sandbox is pinned to the attempt and the approved image digest. The dispatcher publishes a continuation after the broker stores a valid runner receipt. An identical receipt replay returns the same digest and leaves the outbox alone. The worker checks the current database deadline before consuming the receipt.

A retryable runner result requeues analysis with the existing backoff and a fresh attempt. Reconciliation retires queued or running sandboxes when their parent job expires. After four expired attempts, the job ends with `attempts_exhausted`. A retryable result accepted during the final active attempt can yield an `ERROR` rehearsal report.
