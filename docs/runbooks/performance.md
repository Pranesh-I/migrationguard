# Operational and performance baseline

Task 076 measures a disposable local staging fixture. These targets are benchmark
budgets for this workload, not a production capacity claim or service SLA.

## Repeat the measurement

Use Python 3.12 with `backend/requirements-dev.lock`, a Linux Docker Engine and
the Docker CLI. Run from the repository root. The host Python needs the same
development dependencies for the guest measurement.

```sh
docker build --target test -t migrationguard-load-tests backend
docker build -t migrationguard-load-guest tools/runner_controller/guest
python scripts/load-test-local.py \
  --test-image migrationguard-load-tests \
  --guest-image migrationguard-load-guest \
  --output /tmp/migrationguard-load-results.json
```

Where a trusted organization CA is required, use the backend Dockerfile's
`--secret id=build_ca,src=/path/to/public-ca.pem` option. Keep certificate
verification and dependency hash checking enabled.

The launcher creates a unique internal Docker network, fresh PostgreSQL 16 and
Redis 7 containers, and a disposable migrated application database with separate
owner and runtime roles. No database or Redis ports are published. It removes
only its own containers and network in `finally`. Rehearsal guests use the real
runtime and immutable image ID, with no network or host mounts. Each guest is
removed before its sample returns. Existing platform services are left running.

The output records runtime versions, engine resources, image IDs, UTC timestamp,
sample counts, targets and individual API timings. A sibling XML file records
pytest outcomes. Run each sample set once, then repeat the identical command
after any application, worker, query, resource or deployment tuning. Retain both
reports and document the change. A failed budget exits nonzero.
The launcher retains service measurements in a sibling `.partial.json` file if
an assertion fails. API reports are seeded with deterministic rehearsal outcomes;
the separate runner samples execute real PostgreSQL guests.

## Workload and budgets

| Measurement | Fixture and clock | Budget |
| --- | --- | --- |
| API p95 | Real TCP HTTP to one Uvicorn process, 4 concurrent authenticated request threads, 200 equally mixed reads of current user, failed job, BLOCK report and PASS report. Four warmup reads excluded. Nearest-rank p95. Tiny synthetic ShopSphere schema, three service observations, two completed reports and one failed job. | p95 ≤ 500 ms, all HTTP 200 with JSON |
| Backlog age | 32 queued UUID jobs sharing one immutable synthetic evidence snapshot, one real Celery prefork child, prefetch 1, one dispatcher batch. Empty baseline and `SELECT 1` static analysis. Includes creation and worker startup in oldest age. | Maximum creation-to-completion age ≤ 60 s, 32 reports, no remaining jobs |
| Celery retries | One preparation failure repeated through four real child-process attempts. Waits for SQL outbox eligibility without advancing any stored timestamps. Dispatcher polls every 100 ms. | Stored delays at least 5, 15, 45 s, total 65–90 s |
| Redis recovery | One broker publication fails through an isolated TCP relay while PostgreSQL retains the queued job. Restore the relay and wait through the real five-second outbox retry, then dispatch to a real worker. | Restoration through completion and worker shutdown ≤ 30 s |
| Runner | Three fresh PostgreSQL guests on the real local Docker runtime, approved ShopSphere bootstrap, add-column success, drop-email execution success and restricted drop-id SQL failure. Timed launch through final removal. | Every guest ≤ 60 s and zero owned containers after each case |
| GitHub publication lag | One terminal no-SQL PR outcome, real PostgreSQL publication outbox and publishing code, deterministic in-process GitHub fixture returning 503 once then success. Waits for the real 30-second retry. | First failed publication through persisted successful receipt 30–45 s, exactly one accepted check |

The benchmark drives dispatcher and publisher ticks directly at 100 ms intervals.
Production dispatcher polling can add about one second and GitHub reconciliation
can add its configured scan interval. Redis fault injection interrupts this
benchmark's connection, rather than stopping a shared Redis server. Existing
queue-loss, worker-kill, duplicate-delivery, fencing and GitHub HTTP uncertainty
integration tests cover correctness separately. Their artificially advanced
retry timestamps must not be reported as recovery latency.

GitHub timing excludes public network latency, installation-token creation and
GitHub service processing. Runner timing covers the guest runtime, not the
separate runner VM's HTTPS polling and platform receipt. Docker Desktop local
measurements do not re-certify dedicated rootless runner deployment isolation.
Repeat on the actual deployment before making production latency commitments.

## Recorded run

Results and the environment for the task 076 run are stored in
[`performance-results/task076.json`](performance-results/task076.json).
The [JUnit evidence](performance-results/task076.xml) records five passing
service scenarios with no skipped tests. All three additional real guest cases
returned the expected outcome and verified removal.

Measured on 15 December 2026 using Docker Desktop's Linux/WSL2 engine 29.6.2,
8 available CPUs and 12,381,216,768 bytes of engine memory. The service test
container used Python 3.12.16, Celery 5.7.0, PostgreSQL 16.14 and Redis 7.4.10.
The runner script ran from Windows against that same Docker engine. Other local
development services remained running, so this is a shared workstation baseline.
The JSON includes immutable test and guest image IDs.

| Measurement | Samples | Actual | Result |
| --- | --- | --- | --- |
| API p95 | 200 reads, concurrency 4 | 152.48 ms, zero errors | Pass |
| Maximum backlog age | 32 jobs | 11.25 s; batch drained in 4.15 s | Pass |
| Real Celery retry sequence | 1 job, 4 attempts | 65.91 s; stored delays 5.02, 15.01, 45.02 s | Pass |
| Redis restoration to completion/shutdown | 1 fault | 9.17 s | Pass |
| Guest launch through removal | 3 guests | 10.95, 7.61, 8.48 s; zero leftovers | Pass |
| GitHub fixture publication retry | 1 fault | 30.05 s | Pass |

No application, database, worker or resource tuning was needed. A fixture cookie
setup error was corrected before the complete recorded run. Production polling,
public GitHub latency and the dedicated runner VM still need their own deployment
measurement if these budgets are to become operational commitments.
