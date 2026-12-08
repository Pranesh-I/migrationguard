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
