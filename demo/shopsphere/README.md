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

## Independent migration cases

Start from the baseline for each file in `migrations/`. The files are separate test inputs. Compose runs only the baseline on startup.

| File | Expected target change |
| --- | --- |
| `01-drop-user-email.sql` | Drops `users.email`, which the planned User and Order service queries read. |
| `02-rename-user-email.sql` | Renames `users.email` to `email_address` and preserves its values. |
| `03-add-nullable-nickname.sql` | Adds a nullable `users.nickname` column without a default. |
| `04-change-user-email-type.sql` | Converts `users.email` from text to binary data. Existing text consumers need to change. |
| `05-create-user-directory-view.sql` | Creates a valid PostgreSQL view for testing MigrationGuard's unsupported DDL handling. |
