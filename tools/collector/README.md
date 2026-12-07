# PostgreSQL schema collector

The collector reads PostgreSQL 16 catalogs and writes one JSON manifest to stdout. It preserves identifiers and column positions, collects definitions and defaults, and lists unsupported objects such as views and triggers. Queries share one repeatable-read, read-only transaction with a 5-second default timeout per statement. Errors go to stderr.

## Collect the local ShopSphere schema

From the repository root, use the `demo` profile. On a fresh setup, `python scripts/dev_env.py` generates a separate `DEMO_COLLECTOR_PASSWORD` in `.env`.

```powershell
docker compose --profile demo run --rm -T schema-collector > shopsphere-manifest.json
```

For a `.env` created before the collector was added, add a separate `DEMO_COLLECTOR_PASSWORD` locally. For a demo volume that has already initialized, run the role setup once after Compose has mounted it and supplied that variable:

```powershell
docker compose --profile demo up -d --wait demo-db
docker compose exec -T demo-db psql -U shopsphere -d shopsphere -f /docker-entrypoint-initdb.d/020-collector-role.sql
```

## Collect any approved PostgreSQL 16 target

Install the repository's locked backend dependencies, inject `COLLECTOR_DATABASE_URL` via the environment, and run:

```powershell
python tools/collector/collect.py --schema public --schema Orders --timeout-ms 5000
```

Use the exact casing of each allowlisted schema. Supply `sslmode=verify-full` and the organization CA for a remote target. The login needs `CONNECT`, catalog access and, where appropriate, schema `USAGE`. It needs no table or column data grants, no ownership of collected objects, and no database or schema creation privileges. Account for privileges inherited through `PUBLIC`, including database `TEMPORARY`. Use a dedicated login for the collector.
