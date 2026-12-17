# Clean-clone development and verification

This guide reproduces local development from an empty checkout. It uses its own platform and ShopSphere fixture databases, generated credentials and Compose project. It is the entry point for a developer who has repository access. The [operator handoff](operator-handoff.md) covers separate staging and production environments.

## 1. Install and check prerequisites

| Tool | Requirement |
| --- | --- |
| Git | Repository access and a working Git credential for the private repository |
| Python | 3.12, available as `python` or `python3` |
| Docker | Linux-container engine, Docker Desktop on Windows/macOS or Docker Engine on Linux |
| Compose | Docker Compose plugin supporting `--wait` and build secrets |
| Node.js and npm | Node 24 with npm, required for frontend commands outside the container |
| Browser | A current Chromium-compatible browser for local UI checks |
| Optional operator tools | GitHub CLI, OpenSSH, age, VMware Workstation and trusted CA configuration, as described in the operator runbooks |

Install [Git](https://git-scm.com/downloads/), [Python 3.12](https://www.python.org/downloads/) and [Node.js 24](https://nodejs.org/en/download) using the supported installer or package manager for your operating system. Select the required Python and Node versions if multiple installations exist. On Windows use [PowerShell 7](https://learn.microsoft.com/en-us/powershell/scripting/install/installing-powershell-on-windows), install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/), start it and select Linux containers. On macOS use Docker Desktop. On Ubuntu follow [Docker Engine installation](https://docs.docker.com/engine/install/ubuntu/) and the [Compose installation guide](https://docs.docker.com/compose/install/) for your distribution. The Compose workflow provides PostgreSQL and Redis in containers. The backend and frontend images use the repository's lockfiles.

Verify your local versions in a terminal.

```sh
git --version
python --version
docker version
docker compose version
node --version
npm --version
```

Use Git through the repository's existing authenticated credential helper or SSH identity. Use the organization's trusted system CA when HTTPS inspection is present. For an inspected development network, set `MIGRATIONGUARD_BUILD_CA` to the approved PEM chain and use the Compose overrides shown below. BuildKit mounts that trust file as a build secret for package retrieval. Keep the file outside the checkout and keep TLS verification enabled.

## 2. Clone and isolate a fresh stack

During the release and handoff phase use the shared candidate branch; after a reviewed release use its approved tag or `main` commit. The following example uses the unique Compose project `mg-handoff` and loopback port 18088. Choose another unused project name or port if necessary and use them consistently in every command.

```sh
git clone --branch phase/release-and-handoff https://github.com/Pranesh-I/migrationguard.git migrationguard-handoff
cd migrationguard-handoff
git status --short
git rev-parse HEAD
python scripts/dev_env.py --port 18088
docker compose -p mg-handoff config --quiet
```

`dev_env.py` generates the five distinct local database/collector credentials in ignored `.env`. It retains an existing file on subsequent runs. Run it once in a truly new checkout. Keep `.env` private and use `config --quiet` to validate interpolation without printing credentials. Use a terminal without inherited deployment environment variables such as `RUNNER_IMAGE_DIGEST`, `GITHUB_*`, database URLs, `APP_ORIGIN` or `COMPOSE_PROJECT_NAME`. The default local app origin is `http://localhost:18088` for this example.

If your development network requires its approved CA, insert `-f compose.yaml -f compose.dev.yaml` after `-p mg-handoff` in **every** following Compose command. For example, on PowerShell:

```powershell
$env:MIGRATIONGUARD_BUILD_CA = 'C:\path\to\approved-development-ca.pem'
docker compose -p mg-handoff -f compose.yaml -f compose.dev.yaml config --quiet
```

On POSIX shells set the same variable with `export MIGRATIONGUARD_BUILD_CA=/path/to/approved-development-ca.pem`.

## 3. Build, migrate and start the local platform

Start only the database and broker, apply the migrations with the migration role, then start the API, web proxy, worker and dispatcher. The dispatcher is explicitly targeted because it has the jobs profile.

```sh
docker compose -p mg-handoff up -d --build --wait platform-db redis
docker compose -p mg-handoff run --rm --build migrate
docker compose -p mg-handoff run --rm migrate alembic current
docker compose -p mg-handoff up -d --build --wait api web worker dispatcher
docker compose -p mg-handoff ps
```

Check the expected migration `0017_retention_markers (head)` for this candidate and the service state. On Windows use `curl.exe`; on Linux/macOS use `curl`.

```powershell
curl.exe -fsS http://localhost:18088/healthz
curl.exe -fsS http://localhost:18088/readyz
docker compose -p mg-handoff exec -T worker celery -A app.jobs.celery_app:celery_app inspect ping --timeout=10
```

Expect liveness `ok`, readiness `ready` with PostgreSQL and Redis true, and a Celery worker reply. The web proxy is the sole default host-published service, bound to loopback. API, platform PostgreSQL, Redis, and internal worker services remain on the private network. For a readiness or job timeout, follow [queue diagnosis](queue.md).

## 4. Exercise authentication and the quick demo

Open `http://localhost:18088/register`, choose a synthetic organization slug such as `shopsphere-handoff`, enter an unused synthetic email such as `operator@example.test`, and choose a private password of at least 12 characters. Registration creates the organization and its admin account. Sign out, then sign back in with the same credentials to verify the session. The local origin must match the configured `APP_ORIGIN`, including port and hostname. Browser mutations use the CSRF token and same-origin session cookie. [Audit and secret controls](audit-and-secrets.md) explains credential and audit behavior.

The API-first demo independently creates a temporary synthetic organization, imports a minimal baseline, ingests observations for User, Order and Payment, queues the email-drop analysis and polls its completed report.

```sh
python scripts/demo-api.py --origin http://localhost:18088 --timeout 180
```

Expect `BLOCK`, `OBSERVED`, rule `schema.drop_column`, and exactly `order-v1` and `user-v1` in `affected_services`. Payment reads the identifier and is absent. The default local stack has no configured rehearsal runner, so static reports can show `SKIPPED`. The real staging demonstration includes PASSED rehearsal when the approved isolated runner is enabled.

## 5. Collect the real ShopSphere fixture and observe service queries

Start the separate synthetic target and build the collector and telemetry adapter containers. They share the demo network. A metadata-only target account collects the baseline while the workload runs read-only queries with the instrumented SQLAlchemy adapter.

```sh
docker compose -p mg-handoff --profile demo up -d --wait demo-db
docker compose -p mg-handoff --profile demo --profile demo-telemetry build schema-collector demo-services
```

On PowerShell 7, create the ignored state directory and collect the manifest as UTF-8 without a byte-order mark.

```powershell
New-Item -ItemType Directory -Force secrets/shopsphere | Out-Null
docker compose -p mg-handoff --profile demo run --rm -T schema-collector |
    Set-Content -Encoding utf8NoBOM secrets/shopsphere/manifest.json
python scripts/demo-bootstrap.py secrets/shopsphere/manifest.json --org shopsphere-handoff --email operator@example.test --origin http://localhost:18088
Get-Content -Raw secrets/shopsphere/telemetry.json |
    docker compose -p mg-handoff --profile demo --profile demo-telemetry run --rm -T demo-services all
```

The equivalent POSIX steps are:

```sh
mkdir -p secrets/shopsphere
chmod 700 secrets/shopsphere
docker compose -p mg-handoff --profile demo run --rm -T schema-collector > secrets/shopsphere/manifest.json
python scripts/demo-bootstrap.py secrets/shopsphere/manifest.json --org shopsphere-handoff --email operator@example.test --origin http://localhost:18088
docker compose -p mg-handoff --profile demo --profile demo-telemetry run --rm -T demo-services all < secrets/shopsphere/telemetry.json
```

Use the actual registered administrator email and slug. Enter the password at the bootstrap prompt. The command finds or creates the ShopSphere project and demo environment, imports/selects the collected baseline, registers `user-v1`, `order-v1`, and `payment-v1`, and stores their scoped telemetry tokens in ignored `secrets/shopsphere/telemetry.json`. Restrict that file and its directory to the local operator. Do not print its token values. The workload must report one result row for each service. Re-run it to refresh coverage without creating a new environment; `--rotate-tokens` explicitly rotates the saved tokens.

In the signed-in dashboard, select the ShopSphere project and its demo environment, then open the dependency explorer. Verify current OBSERVED coverage with recent heartbeats for the three versions. The `public.users.email` column has User and Order observations; `public.users.id` has a Payment observation. The baseline manifest contains `orders`, `payments` and `users`. To analyze that collected baseline, open **Migrations and jobs**, choose `demo/shopsphere/migrations/01-drop-user-email.sql` under **SQL files**, select **Upload and analyze**, and open the job's finished report. Expect BLOCK/HIGH/OBSERVED and exactly User and Order in the affected versions. Local rehearsal is SKIPPED under the default development configuration. The [fixture guide](../../demo/shopsphere/README.md), [collector guide](../../tools/collector/README.md) and [demo evidence](../demo.md) explain the real target, staged rename and approved staging PR controls.

## 6. Run tests and prepare for release

Run backend checks against the isolated Compose project. Unit and contract selections avoid duplicate integration tests. The full integration selection uses disposable test databases and must pass before release approval.

```sh
docker compose -p mg-handoff run --rm --build tests python -m pip check
docker compose -p mg-handoff run --rm tests python -m ruff check .
docker compose -p mg-handoff run --rm tests python -m pytest -p no:cacheprovider -m "unit and not contract"
docker compose -p mg-handoff run --rm tests python -m pytest -p no:cacheprovider -m "contract and not integration"
docker compose -p mg-handoff run --rm tests python -m pytest -p no:cacheprovider -m integration
```

For a short regression covering the handoff's collector, recipe and retention workflows, run:

```sh
docker compose -p mg-handoff run --rm tests python -m pytest -p no:cacheprovider tests/integration/test_schema_collector.py tests/integration/test_staged_rename.py tests/integration/test_github_reconciliation.py tests/integration/test_operations.py
```

For frontend checks, use Node 24 and the lockfile from the same checkout. A direct frontend dev server uses its documented local API proxy on port 8080; the Compose frontend above uses the isolated port directly.

```sh
cd frontend
npm ci
npm run lint
npm test
npm run build
cd ..
```

The root README and [CI workflow](../../.github/workflows/ci.yml) describe remaining adapter, runner, image, security and browser tests. Browser fixtures need disposable PostgreSQL and Redis connection URLs and a matching Playwright Chromium installation. Keep their connection details private. Actual staging GitHub checks require an installed GitHub App, an approved repository/environment binding and an independently audited rehearsal runner. Follow the [GitHub App guide](github-demo.md) and [operator handoff](operator-handoff.md), then verify the signed current-head workflow. The release gate uses all five required checks on the exact reviewed commit.

## 7. Stop the isolated stack

```sh
docker compose -p mg-handoff --profile demo --profile demo-telemetry --profile jobs down
```

This keeps the named database volumes for later local work. Use a unique fresh project for clean verification. Only when you intend to erase that explicitly named synthetic verification stack, add `--volumes` to its down command. Keep generated credentials and local state private or revoke and discard them when the verification stack is removed. Do not include `.env`, telemetry state, raw logs or passwords in handoff artifacts.

See [task 088 verification](task-088-verification.md) for the fresh-clone evidence and [operator handoff](operator-handoff.md) for environment operations.
