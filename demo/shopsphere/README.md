# ShopSphere target fixture

`demo-db` runs PostgreSQL 16 on the Compose `demo` network with its own credentials and volume. On first initialization it loads `baseline/010-schema-and-seed.sql`. The target has three users, four orders, and three payments with fixed values and UTC timestamps. Orders reference users, and payments reference orders. Primary keys, uniqueness, status and amount checks, and lookup indexes provide catalog metadata for the collector.

Start the fixture and list its tables from the repository root:

```powershell
docker compose --profile demo up -d --wait demo-db
docker compose exec -T demo-db psql -U shopsphere -d shopsphere -c '\dt public.*'
```

PostgreSQL runs initialization scripts only on a fresh data volume. Use a separate Compose project name to verify a fresh boot while keeping an existing demo or platform volume intact.

See the [schema collector guide](../../tools/collector/README.md) to export this fixture's catalog using the metadata-only login.

## Independent migration cases

Start from the baseline for each file in `migrations/`. The files are separate test inputs. Compose runs only the baseline on startup.

| File | Expected target change |
| --- | --- |
| `01-drop-user-email.sql` | Drops `users.email`, which the planned User and Order service queries read. |
| `02-rename-user-email.sql` | Renames `users.email` to `email_address` and preserves its values. |
| `03-add-nullable-nickname.sql` | Adds a nullable `users.nickname` column without a default. |
| `04-change-user-email-type.sql` | Converts `users.email` from text to binary data. Existing text consumers need to change. |
| `05-create-user-directory-view.sql` | Creates a valid PostgreSQL view for testing MigrationGuard's unsupported DDL handling. |
