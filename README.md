# MigrationGuard

MigrationGuard evaluates proposed PostgreSQL migrations against a schema baseline and the database dependencies observed from active service versions. Its planned workflow combines SQL analysis, rehearsals on synthetic data, and pull request checks.

## Local development

Use Python 3.12, Node.js 24, and Docker with Linux containers. From the repository root:

```powershell
python scripts/dev_env.py
docker compose config --quiet
docker compose up --build -d --wait
docker compose run --rm migrate
docker compose up -d --build dispatcher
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

The demo above covers the baseline, static analysis and durable jobs from start to finish. Rehearsal, the GitHub check and the dashboard come in later phases. [Report contract `report-v1`](docs/report-contract.md) describes the report format, and the [staged rename](demo/shopsphere/README.md#staged-rename-expand-and-contract) shows the safe alternative to a destructive change.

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

- **No rehearsal yet.** The worker has no rehearsal runner until the Rehearsal phase (tasks 052–060), so every report shows `rehearsal: SKIPPED`. HIGH findings still BLOCK, but no report can PASS yet. Low-risk changes report REVIEW with `rehearsal_skipped`.
- **Only instrumented reads are observed.** Evidence comes from the SQLAlchemy adapter and from declared dependencies. Other database clients, ad hoc scripts, batch jobs, and views, functions or triggers inside the database are not observed. Declare them with an expiry and provenance.
- **Some queries cannot be attributed.** Queries the adapter cannot resolve are counted, not guessed. This includes ambiguous or unknown columns, unproven `search_path`, views and partitions, and oversized templates. Any such query makes coverage `UNKNOWN` with `unresolved_queries`. Dropped observations, missing or stale heartbeats, snapshot mismatches, missing inventory or baseline, and cutoff overlaps also make coverage `UNKNOWN`.
- **A missing observation is evidence only with full coverage.** "Not observed" counts only when coverage is `OBSERVED`. With `UNKNOWN` coverage, a change that would otherwise be low risk is REVIEW.
- **No `search_path` resolution.** Snapshots carry no verified `search_path`, so unqualified names in migrations are resolved conservatively. Schema-qualify objects in migration files.
- **Out of scope for v1:** other database engines and SQL dialects, live database connections, source-code scanning, and database log ingestion.

## Repository layout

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

- Use `main` as the default branch. Name work branches with a short type prefix and a kebab-case description, such as `feat/snapshot-import` or `fix/query-parser`.
- Use `snake_case` for Python packages, modules, functions, and PostgreSQL identifiers. Name React components and their files in `PascalCase`, such as `MigrationReport.tsx`.
- Use kebab-case for filenames and directories outside language-specific naming conventions, such as `snapshot-import.md`. Name architecture decision records `NNNN-short-title.md` and keep them in `docs/adr/`.
- Save text as UTF-8 with a final newline. Use LF line endings for text and scripts.

## Local configuration

`.env.example` lists blank configuration placeholders. `scripts/dev_env.py` creates separate local passwords for PostgreSQL administration, API requests, migrations, and the demo database. Keep credentials in local configuration or the deployment secret store. Use synthetic data in committed examples and fixtures.

Application error responses and logs omit raw error details. The proxy logs status, method, timing, and the request ID. Compose rotates its JSON logs at 10 MB with three files per service.

See [Audit and secret controls](docs/runbooks/audit-and-secrets.md) for credential injection, request correlation, and audit retention.
