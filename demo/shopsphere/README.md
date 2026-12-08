# ShopSphere target fixture

`demo-db` runs PostgreSQL 16 on the Compose `demo` network with its own credentials and volume. On first initialization it loads `baseline/010-schema-and-seed.sql`. The target has three users, four orders, and three payments with fixed values and UTC timestamps. Orders reference users, and payments reference orders. Primary keys, uniqueness, status and amount checks, and lookup indexes provide catalog metadata for the collector.

Start the fixture and list its tables from the repository root:

```powershell
docker compose --profile demo up -d --wait demo-db
docker compose exec -T demo-db psql -U shopsphere -d shopsphere -c '\dt public.*'
```

PostgreSQL runs initialization scripts only on a fresh data volume. Use a separate Compose project name to verify a fresh boot while keeping an existing demo or platform volume intact.

See the [schema collector guide](../../tools/collector/README.md) to export this fixture's catalog using the metadata-only login.

## Register the reference schema in MigrationGuard

Apply the Platform database migrations and start its API. Register an admin, then create a project and an environment whose `allowed_schemas` includes `public`. Export ShopSphere and pass the environment UUID and the admin email to the importer:

```powershell
docker compose --profile demo run --rm -T schema-collector > shopsphere-manifest.json
python scripts/import_snapshot.py shopsphere-manifest.json --environment-id YOUR_ENVIRONMENT_UUID --email demo-admin@example.test --select-baseline
```

The importer prompts for the admin password. The result contains the immutable snapshot ID and, with `--select-baseline`, the environment's selected baseline ID. Importing another snapshot adds history. Choose its ID explicitly to change the baseline. In Swagger, use `GET /api/v1/environments/{environment_id}/snapshots` for history and `GET /api/v1/snapshots/{snapshot_id}` for its stored manifest.

## Run the three instrumented demo services

On a fresh setup, generate the local Compose credentials with `python scripts/dev_env.py`.
Register a MigrationGuard admin in Swagger at `http://localhost:8080/api/v1/docs` if
the demo organization does not already exist. From the repository root:

```powershell
docker compose --profile tools run --rm migrate
docker compose --profile demo up -d --wait web demo-db
New-Item -ItemType Directory -Force secrets/shopsphere | Out-Null
docker compose --profile demo build schema-collector
docker compose --profile demo run --rm -T schema-collector |
    Set-Content -Encoding utf8NoBOM secrets/shopsphere/manifest.json
python scripts/demo-bootstrap.py secrets/shopsphere/manifest.json --org YOUR_ORG_SLUG --email YOUR_ADMIN_EMAIL
Get-Content -Raw secrets/shopsphere/telemetry.json |
    docker compose --profile demo run --rm -T demo-services all
```

Bootstrap registers the ShopSphere project, environment, and `user-v1`,
`order-v1`, and `payment-v1` versions, selects the fixture baseline, and writes
telemetry credentials to the ignored `secrets/shopsphere/telemetry.json`.
The demo reads that file through standard input to keep tokens out of command
arguments and container environment variables. Rerunning bootstrap reuses
existing inventory and credentials. Add `--rotate-tokens` to replace the three
stored secrets. Use `--origin` when the platform runs on a different port.

Pass `user`, `order`, or `payment` in place of `all` to run one query.
User and Order read `public.users.email`. Payment joins on
`public.users.id`. Each query uses a read-only PostgreSQL connection and
sends dependency metadata with its own registered version.

To refresh the three heartbeats without running fixture queries:

```powershell
Get-Content -Raw secrets/shopsphere/telemetry.json |
    docker compose --profile demo run --rm -T --entrypoint python demo-services -m demo.shopsphere.services.heartbeat
```

Use the environment ID printed by bootstrap in Swagger's
`GET /api/v1/environments/{environment_id}/dependencies`. Filter to
`schema=public`, `table=users`, and `column=email` to see User and Order.
Query `column=id` and `version=payment-v1` to find Payment. The coverage section
shows each registered version's latest heartbeat.

## Independent migration cases

Start from the baseline for each file in `migrations/`. The files are separate test inputs. Compose runs only the baseline on startup.

| File | Expected target change |
| --- | --- |
| `01-drop-user-email.sql` | Drops `users.email`, which the User and Order service queries read. |
| `02-rename-user-email.sql` | Renames `users.email` to `email_address` and preserves its values. |
| `03-add-nullable-nickname.sql` | Adds a nullable `users.nickname` column without a default. |
| `04-change-user-email-type.sql` | Converts `users.email` from text to binary data. Existing text consumers need to change. |
| `05-create-user-directory-view.sql` | Creates a valid PostgreSQL view for testing MigrationGuard's unsupported DDL handling. |

## Staged rename: expand and contract

`02-rename-user-email.sql` renames `users.email` in one step, which breaks every running User and Order version. `migrations/staged-rename/` shows the safe path in four ordered steps. Each step builds on the schema the previous step left, so apply and analyze them in order.

| Step | Migration | Active versions | MigrationGuard result | Before moving on |
| --- | --- | --- | --- | --- |
| 1. Expand | `01-expand.sql` adds nullable `email_address` | user-v1, order-v1, payment-v1 | LOW, PASS after rehearsal | v1 reads and writes are unchanged |
| 2. Dual write and backfill | `02-dual-write.sql` adds a sync trigger | adds user-v2 | REVIEW: the trigger and function are not modeled | Run `fixtures/staged-rename/backfill-batch.sql` until it updates 0 rows. `invariants.sql` must report 0 missing, 0 unsynchronized and 0 duplicate rows. |
| 3. Reader switch | `03-reader-switch.sql` makes `email_address` NOT NULL and UNIQUE | adds order-v2 | REVIEW: `set_not_null`, `add_constraint` | v1 and v2 return the same email for every user. Retire the v1 versions and collect fresh telemetry. |
| 4. Contract | `04-contract.sql` drops `email` and the trigger | user-v2, order-v2, payment-v1 | BLOCK, HIGH `drop_column` | Removal review below |

Before the contract step, old and new versions coexist. `user-v1` writes only `email`, `user-v2` writes only `email_address`, and the trigger keeps both columns identical, rejecting any write that would set them apart. The backfill copies at most 500 rows per run in a short transaction, so it can stop and resume safely. During the rollback window after the reader switch, a redeployed v1 version still works. [`fixtures/staged-rename/versions.json`](fixtures/staged-rename/versions.json) contains each version's queries.

### Review evidence for removal

MigrationGuard still blocks the final `DROP COLUMN`, because a destructive change never passes automatically. What changes is the evidence in the report. If the drop is analyzed too early, `user-v1` and `order-v1` are listed as affected. Once they are retired, they appear only as historical evidence, and the affected list is empty. The owner approves the exception through the organization's change-control process after checking:

- **Deployed versions:** no active version reads or writes `email`.
- **Query evidence:** the v2 versions report OBSERVED coverage and read only `email_address`.
- **Backfill:** the invariants stayed at zero, and the trigger blocked diverging writes.
- **Rollback window:** it has passed, and no v1 redeploy is planned.
- **Rare paths:** batch jobs, reports and scripts are checked, and unobserved readers are declared as dependencies.

[`fixtures/staged-rename/steps.json`](fixtures/staged-rename/steps.json) records each step's versions, expected findings, exit criteria and this checklist. `backend/tests/integration/test_staged_rename.py` walks all four steps on a disposable PostgreSQL database and enforces every expectation in it. To run it from the repository root:

```powershell
docker compose run --rm --build tests python -m pytest -p no:cacheprovider tests/integration/test_staged_rename.py
```
