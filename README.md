# MigrationGuard

MigrationGuard evaluates proposed PostgreSQL migrations against a schema baseline and the database dependencies observed from active service versions. Its dashboard supports inventory, evidence exploration, migration submission, job tracking and authenticated reports. A separately audited runner performs synthetic rehearsals, and the configured GitHub App publishes pull request checks.

## Local development

Use Git, Python 3.12 and Docker with Linux containers and the Compose plugin. Node.js 24 is required for frontend work outside Docker. The [clean-clone guide](docs/runbooks/clean-clone.md) covers installation, isolated development, authentication, the collector and verification. From the repository root:

```powershell
python scripts/dev_env.py
docker compose config --quiet
docker compose up --build -d --wait platform-db redis
docker compose run --rm --build migrate
docker compose up --build -d --wait api web worker dispatcher
curl.exe -fsS http://localhost:8080/healthz
curl.exe -fsS http://localhost:8080/readyz
```

Open `http://localhost:8080` for the frontend. Liveness checks the API process. Readiness also checks PostgreSQL and Redis. The web service is the only default host-published service and binds to loopback. For a second checkout, run `python scripts/dev_env.py --port 8081` before the first boot and use its corresponding URL. On macOS or Linux, use `curl`.

On a development network that inspects HTTPS, point `MIGRATIONGUARD_BUILD_CA` to your existing trusted CA PEM and use `docker compose -f compose.yaml -f compose.dev.yaml` in the commands. BuildKit mounts the certificate only while fetching dependencies.

| Task | Command from the root |
| --- | --- |
| See running services | `docker compose ps` |
| Operate or recover the analysis queue | [Queue runbook](docs/runbooks/queue.md) |
| Inspect API and web logs | `docker compose logs --tail 100 api web` |
| Apply platform migrations | `docker compose run --rm migrate` |
| Run Python unit tests | `docker compose run --rm --build tests python -m pytest -p no:cacheprovider -m unit` |
| Run Python integration tests | `docker compose run --rm --build tests python -m pytest -p no:cacheprovider -m integration` |
| Start the separate local demo database | `docker compose --profile demo up -d --wait demo-db` |
| Check the demo database | `docker compose exec demo-db pg_isready -U shopsphere -d shopsphere` |
| Stop the local stack and demo services | `docker compose --profile demo --profile jobs down` |

On its first boot with an empty volume, the demo database loads the [ShopSphere schema and synthetic data](demo/shopsphere/README.md). The Python integration suite creates and removes a disposable database with its own runtime and migration roles. The platform database volume remains available after `docker compose down`.

For frontend work, run `npm ci`, `npm run dev`, `npm run lint`, `npm test`, and `npm run build` from `frontend/`. The development server forwards API calls to the local stack on port 8080.

The backend locks target Python 3.12 on Linux. Inside `backend/`, use pip-tools to regenerate them:

```sh
python -m pip install pip-tools==7.7.0
pip-compile --generate-hashes --strip-extras --no-emit-index-url --no-emit-trusted-host --output-file=requirements.lock pyproject.toml
pip-compile --generate-hashes --strip-extras --no-emit-index-url --no-emit-trusted-host --extra=dev --constraint=requirements.lock --output-file=requirements-dev.lock pyproject.toml
```

## API-first ShopSphere demo

After starting the local stack and dispatcher above, run this from the repository root:

```powershell
python scripts/demo-api.py --origin http://localhost:8080
```

The script creates a fresh synthetic organization and imports a small ShopSphere snapshot. It registers User, Order, and Payment versions, ingests one metadata-only telemetry batch per service, and submits the staged email-drop migration. The worker analyzes the upload and the script polls the job until it can retrieve the report. The demo uses the API and worker services with no separate demo database or browser setup.

A successful run prints a `BLOCK` report ID with User `user-v1` and Order `order-v1` as the two affected service versions. Payment observes the user ID column and is excluded from the finding. The script keeps credentials in process memory, revokes the temporary telemetry tokens, and signs out. Each run leaves synthetic inventory and its report in the local platform database for inspection.

`--origin` must match the stack's configured `APP_ORIGIN`. Use `--timeout` to change the 90-second job polling deadline. For a stalled job, use the [queue runbook](docs/runbooks/queue.md).

## Analysis milestone: supported operations and coverage gaps

The demo above covers the baseline, static analysis and durable jobs from start to finish. Use the dashboard for the same inventory, upload and report workflow. Rehearsal requires the separately audited runner and GitHub publication requires an installed App and approved binding. [Report contract `report-v1`](docs/report-contract.md) describes the report format, and the [staged rename](demo/shopsphere/README.md#staged-rename-expand-and-contract) shows the safe alternative to a destructive change.

### Supported operations

The `postgresql-v1` rule catalog models PostgreSQL 16 plain SQL bundles, applied in file order on the selected baseline snapshot.

| Statement | Result |
| --- | --- |
| `DROP TABLE`, `DROP COLUMN`, `RENAME TABLE`, `RENAME COLUMN` | HIGH. Lists active service versions with matching evidence. CRITICAL across several configured critical objects. |
| `ADD COLUMN`, nullable, no default | LOW |
| `ADD COLUMN` with a default, or `NOT NULL` | MEDIUM. HIGH for `NOT NULL` without a default when the fixture seed has rows. |
| `ADD COLUMN` on a table read by `SELECT *` or positional `INSERT` | MEDIUM, naming the affected versions |
| `CREATE TABLE` with plain columns | LOW |
| `ALTER COLUMN TYPE`, `SET NOT NULL` | MEDIUM. HIGH once incompatibility is proven. |
| `DROP NOT NULL`, `CREATE INDEX`, `DROP INDEX`, `ADD CONSTRAINT`, `DROP CONSTRAINT` | MEDIUM |

Supported column types are `text`, `varchar`, `char`, `smallint`, `int`, `bigint`, `numeric`, `real`, `double precision`, `boolean`, `date`, `time`, `timestamp`, `timestamptz`, `uuid`, `bytea`, `json` and `jsonb`. `BEGIN` and `COMMIT` are allowed.

Any other statement becomes a MEDIUM `schema.unsupported_operation` finding with a reason code. Because the analyzer stops modeling the schema after it, the report is REVIEW with `unsupported_change`. Examples:

- views, functions and triggers;
- data changes such as `UPDATE`, and `COPY`;
- `CASCADE` and multi-object drops;
- other column types, collations and expression defaults;
- SQL the parser cannot read.

### Coverage gaps

- **Rehearsal requires deployment verification.** With no audited runner digest configured, reports show `rehearsal: SKIPPED`. HIGH findings still BLOCK and low-risk changes report REVIEW with `rehearsal_skipped`. Enable a digest only after the [runner deployment audit](docs/runbooks/runner.md) passes.
- **Only instrumented reads are observed.** Evidence comes from the SQLAlchemy adapter and from declared dependencies. Other database clients, ad hoc scripts, batch jobs, and views, functions or triggers inside the database are not observed. Declare them with an expiry and provenance.
- **Some queries cannot be attributed.** Queries the adapter cannot resolve are counted, not guessed. This includes ambiguous or unknown columns, unproven `search_path`, views and partitions, and oversized templates. Any such query makes coverage `UNKNOWN` with `unresolved_queries`. Dropped observations, missing or stale heartbeats, snapshot mismatches, missing inventory or baseline, and cutoff overlaps also make coverage `UNKNOWN`.
- **A missing observation is evidence only with full coverage.** "Not observed" counts only when coverage is `OBSERVED`. With `UNKNOWN` coverage, a change that would otherwise be low risk is REVIEW.
- **No `search_path` resolution.** Snapshots carry no verified `search_path`, so unqualified names in migrations are resolved conservatively. Schema-qualify objects in migration files.
- **Out of scope for v1:** other database engines and SQL dialects, live database connections, source-code scanning, and database log ingestion.

## Release-candidate verification

The release-candidate workflow runs the required checks locally and on a PR to protected `main`. Use a clean clone of the candidate branch, Python 3.12, Node 24 and Linux Docker.
Keep the development stack's unique credentials in its ignored `.env` file.
Use a unique Compose project name and port for the clone so its database and
networks are isolated from existing development work.

```sh
git clone --branch phase/release-and-handoff https://github.com/Pranesh-I/migrationguard.git migrationguard-rc
cd migrationguard-rc
python scripts/dev_env.py --port 18078
docker compose -p migrationguard-rc config --quiet
docker compose -p migrationguard-rc up --build -d --wait platform-db redis
docker compose -p migrationguard-rc run --rm --build migrate
docker compose -p migrationguard-rc up --build -d --wait api web worker dispatcher
python scripts/demo-api.py --origin http://localhost:18078
```

On a network with inspected HTTPS, use the documented `MIGRATIONGUARD_BUILD_CA`
setting and both Compose files for every command. The development override covers
API, worker, dispatcher, migrations, tests and collector builds. After the demo,
run these backend checks from the root against that isolated stack:

```sh
docker compose -p migrationguard-rc run --rm --build tests python -m pip check
docker compose -p migrationguard-rc run --rm tests python -m ruff check .
docker compose -p migrationguard-rc run --rm tests python -m pytest -p no:cacheprovider -m "unit and not contract"
docker compose -p migrationguard-rc run --rm tests python -m pytest -p no:cacheprovider -m "contract and not integration"
docker compose -p migrationguard-rc run --rm tests python -m pytest -p no:cacheprovider -m integration
```

The integration selection includes
`test_populated_revision_0009_upgrades_and_finishes_existing_job`: it creates a
database at revision `0009_analysis_jobs`, persists tenant inventory, immutable
analysis evidence, a queued job and its outbox event, upgrades through the current
head twice, verifies data and runtime grants, then completes the original job
exactly once. It uses a disposable database and never downgrades the live stack.

For the remaining local checks, install the locked backend development environment
and run the following from the repository root:

```sh
python -m ruff check --line-length 100 --target-version py312 --select E,F,I tools/sqlalchemy_adapter
python -m ruff check --config backend/pyproject.toml scripts/security-scan.py scripts/tests
python -m pytest -c backend/pyproject.toml scripts/tests
python -m pytest tools/sqlalchemy_adapter/tests
cd frontend
npm ci
npm run lint
npm test
npm run build
```

Run `npm run test:browser` from `frontend/` with `TEST_DATABASE_ADMIN_URL` and
`TEST_REDIS_URL` pointing to disposable PostgreSQL/Redis services, and install
Chromium first with `npx playwright install chromium`. The browser fixture creates
its own application database. CI supplies these services directly. Do not publish
the platform database just to run browser tests. See
[`ci.yml`](.github/workflows/ci.yml) for the exact Linux commands and environment.

Build the runtime images and verify the real guest:

```sh
docker build --target runtime -t migrationguard/backend:rc backend
docker build -f frontend/Dockerfile -t migrationguard/web:rc .
docker build --iidfile /tmp/migrationguard-guest.iid tools/runner_controller/guest
python tools/runner_controller/guest/smoke.py "$(cat /tmp/migrationguard-guest.iid)"
TEST_REHEARSAL_IMAGE="$(cat /tmp/migrationguard-guest.iid)" PYTHONPATH=backend:. python -m pytest tools/runner_controller/tests
python scripts/security-scan.py
```

Use Docker's existing build-CA secret option where necessary. The last two shell
commands use POSIX syntax; in PowerShell set the corresponding environment
variables with `$env:` and read the image ID with `Get-Content`. The
[security runbook](docs/runbooks/security-checks.md) explains reviewed findings,
and the [performance runbook](docs/runbooks/performance.md) covers operational
measurements.

Retain sanitized results only: command/check name, commit SHA, duration, exit
status, test counts, image IDs, migration revisions and CI run/PR links. Keep raw
local failure logs private; omit environment dumps, credentials, request bodies,
DSNs and SQL from shared evidence. Security artifacts are already redacted. CI
failure artifacts contain only the bounded integration status summary.

All five required checks (`backend`, `integration`, `frontend`, `images`,
`security`) must pass on the candidate PR. Main's active ruleset requires the PR,
up-to-date checks and resolved conversations, blocks deletion and force pushes,
and permits **merge commits only**. Choose **Create a merge commit** to preserve
the individual task commits. A PR is not a released candidate on main until that
merge succeeds. Keep the new guest digest disabled on a deployment until its
dedicated runner audit passes.

Stop only this verification stack after use:

```sh
docker compose -p migrationguard-rc --profile demo --profile jobs down
```

## Operator handoff

Start with the [clean-clone guide](docs/runbooks/clean-clone.md) to reproduce the local workflow and the [operator handoff](docs/runbooks/operator-handoff.md) for environment ownership, release admission, credentials, monitoring, incident recovery and acceptance evidence.

The [ShopSphere demo record](docs/demo.md) includes authenticated staging report captures and current-head GitHub check links for the golden PR and the four controls. The staged migration fixture records bounded backfill, synchronized readers and contract review requirements. The [architecture decision records](docs/adr/README.md) explain the technology and trust-boundary decisions.

The initial operational targets are staging submission p95 below 500 ms, oldest queued work below 120 seconds, and restore within one hour from a recovery point at most 24 hours old. See [measured performance](docs/runbooks/performance.md), [backup and recovery](docs/runbooks/backup.md), and [incident and retention policy](docs/runbooks/incidents.md). Production capacity requires measurements on the deployment and representative workload. After retention expires, original migration or frozen input details and exact replay may no longer be available; report hashes, summaries and access controls are preserved according to the documented policy.

## Repository layout

For the separate local VMware staging and production platforms and dedicated
runners, see [local host provisioning](docs/runbooks/local-vmware-hosts.md).
Use [environment operations](docs/runbooks/environment-ops.md) for protected
runtime secrets, deployment SSH access and host monitoring.
The [immutable release workflow](docs/runbooks/immutable-release.md) builds the
backend and web images once and attaches their digest manifest to versioned releases.
The [delivery workflow](docs/runbooks/staging-production-delivery.md) deploys that
manifest to staging and promotes the same signed result to reviewed production.
The [backup runbook](docs/runbooks/backup.md) covers encrypted database backups,
off-host verification, clean restoration and Redis job recovery.

| Directory | Purpose |
| --- | --- |
| `.github/` | Pull request template and space for CI, release, and deployment workflows |
| `backend/` | Python application packages, Alembic migrations, and unit, integration, and contract tests |
| `frontend/` | React and TypeScript API clients, features, routes, and tests |
| `tools/` | Schema collector, SQLAlchemy adapter, and runner controller |
| `demo/shopsphere/` | Synthetic baselines, fixtures, migrations, and demo services |
| `infra/` | Proxy and deployment configuration |
| `docs/` | Architecture decision records and operational runbooks |
| `scripts/` | Local development and operational scripts |

## Naming conventions

- Keep Release and handoff tasks 079–090 together on `phase/release-and-handoff`.
  Commit each task on that shared branch and preserve the individual commits
  with a normal merge commit when merging the phase PR.
- Use `main` as the default branch. Name work branches with a short type prefix and a kebab-case description, such as `feat/snapshot-import` or `fix/query-parser`.
- Use `snake_case` for Python packages, modules, functions, and PostgreSQL identifiers. Name React components and their files in `PascalCase`, such as `MigrationReport.tsx`.
- Use kebab-case for filenames and directories outside language-specific naming conventions, such as `snapshot-import.md`. Name architecture decision records `NNNN-short-title.md` and keep them in `docs/adr/`.
- Save text as UTF-8 with a final newline. Use LF line endings for text and scripts.

## Local configuration

`.env.example` lists blank configuration placeholders. `scripts/dev_env.py` creates separate local passwords for PostgreSQL administration, API requests, migrations, and the demo database. Keep credentials in local configuration or the deployment secret store. Use synthetic data in committed examples and fixtures.

Application error responses and logs omit raw error details. The proxy logs status, method, timing, and the request ID. Compose rotates its JSON logs at 10 MB with three files per service.

See [Audit and secret controls](docs/runbooks/audit-and-secrets.md) for credential injection, request correlation, and audit retention.
