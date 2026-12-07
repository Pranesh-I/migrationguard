# SQLAlchemy telemetry adapter

Install the repository's locked backend dependencies on the application side.
Give the adapter the `sha256` and `manifest` from a pinned MigrationGuard snapshot
detail response. Attach it once to the PostgreSQL engine for that target.

```python
from tools.sqlalchemy_adapter import SnapshotResolver, TelemetryAdapter

resolver = SnapshotResolver(snapshot_detail, search_path=("public",))
telemetry = TelemetryAdapter(target_engine, resolver, version="orders-v1")
telemetry.flush(send_batch, heartbeat=True)
```

Run `flush` from a background worker or a periodic application task. Supply a
transport callable that receives JSON bytes and returns `True` after acceptance.
The caller owns transport, scheduling and backoff. Failed sends retain the
same payload and batch UUID until accepted. A heartbeat can send an empty
batch. Call `close()` as part of shutdown to detach the listener.

## Send batches to MigrationGuard

Import a snapshot for the target environment before enabling the adapter. An org
admin issues a credential with `POST /api/v1/services/{service_id}/telemetry-tokens`
and the environment ID. Store the returned secret in the application's secret
store. Give its transport to the background worker. For example, with a shared
`httpx.Client` configured with the MigrationGuard base URL and a request timeout:

```python
def send_batch(payload):
    response = client.post(
        "/api/v1/telemetry/query-batches",
        headers={
            "Authorization": f"Bearer {telemetry_secret}",
            "Content-Type": "application/json",
        },
        content=payload,
    )
    response.raise_for_status()
    return response.status_code == 200
```

The server derives the organization, project, environment and service from the
token. A `200` acknowledges both first-time and duplicate batches. Retry
transient failures with the same payload and follow the `Retry-After` header
on a `429`. The default per-token budget is 120 requests per 60 seconds.
The API accepts JSON up to 256 KiB, with a 24-hour submission window and up to
five minutes of future skew. A `422` signals an invalid or expired batch.

A batch's `sent_at` is fixed when it leaves the local queue for its first
attempt. A snapshot hash must belong to the configured target. A known older
snapshot is accepted with `snapshot_matches_baseline: false`, and its hash
stays attached to the stored observations and heartbeat.

## Configure the target engine

Set `search_path` only when the target engine's effective schema order is fixed
and matches the supplied names, with no other schemas or temporary relations
shadowing those names. Omit it when the order is unknown. Unqualified references
then produce a coverage gap. A connection can also set the execution option
`migrationguard_unproven_search_path=True` to require explicit qualification.
Pass `migrationguard_telemetry_skip=True` on statements used for setup or
instrumentation. Attach the adapter to the target engine only.

The adapter counts SQLAlchemy execution events. It resolves ordinary named
tables, aliases, explicit join conditions and columns used by reads and writes.
It records wildcard row shape, positional insert dependencies and ordinary
relation use, including `COUNT(*)`. CTEs, derived tables, natural or `USING`
joins, views, ambiguous fields and unknown scope produce coverage gaps. It
handles standard PostgreSQL `$1`, SQLAlchemy named binds, and psycopg `%s` or
`%(name)s` templates. Unrecognized syntax produces a gap.

Batches carry snapshot hashes, service versions, stable IDs, UTC timestamps,
schema identifiers, operations, dependency kinds and coverage counters. The
listener discards the parsed query after resolution. Its queue stores no SQL
templates, bind values, result rows, connection strings or parser diagnostics.
