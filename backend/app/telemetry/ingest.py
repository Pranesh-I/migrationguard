"""Record a receipt and update scoped UTC buckets within one transaction."""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.schemas.telemetry import QueryBatch, QueryBatchReceipt
from app.core.errors import ApiError
from app.db.models import (
    CoverageBucket,
    Environment,
    ObservationBucket,
    SchemaSnapshot,
    ServiceToken,
    TelemetryBatch,
)

MAX_AGE = timedelta(hours=24)
MAX_FUTURE_SKEW = timedelta(minutes=5)


def _validate_times(batch: QueryBatch, now: datetime) -> None:
    earliest, latest = now - MAX_AGE, now + MAX_FUTURE_SKEW
    observation_latest = min(latest, batch.sent_at)
    if not earliest <= batch.sent_at <= latest or any(
        not earliest <= item.observed_at <= observation_latest for item in batch.observations
    ):
        raise ApiError(422, "telemetry_time_out_of_range", "Telemetry timestamps are out of range")


def _check_snapshot(db: Session, token: ServiceToken, batch: QueryBatch) -> bool:
    manifest = db.scalar(
        select(SchemaSnapshot.manifest).where(
            SchemaSnapshot.org_id == token.org_id, SchemaSnapshot.project_id == token.project_id,
            SchemaSnapshot.environment_id == token.environment_id,
            SchemaSnapshot.target_key == token.target_key,
            SchemaSnapshot.sha256 == batch.snapshot_sha256,
        ).limit(1)
    )
    if manifest is None:
        raise ApiError(422, "invalid_telemetry_snapshot", "Snapshot is unknown for this target")

    if batch.observations:
        tables = {
            (schema["name"], table["name"]): {column["name"] for column in table["columns"]}
            for schema in manifest["schemas"] for table in schema["tables"]
        }
        for item in batch.observations:
            columns = tables.get((item.schema_name, item.table))
            if columns is None or (item.column and item.column not in columns):
                raise ApiError(
                    422, "invalid_telemetry_object", "Observation is outside the pinned snapshot",
                )

    baseline_sha256 = db.scalar(
        select(SchemaSnapshot.sha256)
        .join(Environment, Environment.baseline_snapshot_id == SchemaSnapshot.id)
        .where(Environment.id == token.environment_id)
    )
    return baseline_sha256 == batch.snapshot_sha256


def _write_observations(db: Session, scope: dict, batch: QueryBatch) -> None:
    rows = {}
    for item in batch.observations:
        key = (item.observed_at.date(), item.schema_name, item.table, item.column,
               item.operation, item.kind)
        if key in rows:
            row = rows[key]
            row["count"] += item.count
            row["first_observed_at"] = min(row["first_observed_at"], item.observed_at)
            row["last_observed_at"] = max(row["last_observed_at"], item.observed_at)
        else:
            rows[key] = {
                **scope, "day": key[0], "schema_name": item.schema_name, "table_name": item.table,
                "column_name": item.column, "operation": item.operation, "kind": item.kind,
                "first_observed_at": item.observed_at, "last_observed_at": item.observed_at,
                "count": item.count,
            }
    if rows:
        table = ObservationBucket.__table__
        # Consistent lock order for different batches that share several bucket keys.
        statement = insert(table).values([rows[key] for key in sorted(rows)])
        incoming = statement.excluded
        db.execute(statement.on_conflict_do_update(
            index_elements=list(table.primary_key.columns),
            set_={
                "count": table.c.count + incoming.count,
                "first_observed_at": func.least(
                    table.c.first_observed_at, incoming.first_observed_at,
                ),
                "last_observed_at": func.greatest(
                    table.c.last_observed_at, incoming.last_observed_at,
                ),
            },
        ))


def _write_coverage(db: Session, scope: dict, batch: QueryBatch, heartbeat: datetime) -> None:
    table = CoverageBucket.__table__
    statement = insert(table).values(
        **scope, day=heartbeat.date(), last_heartbeat_at=heartbeat,
        seen=batch.coverage.seen, unresolved=batch.coverage.unresolved,
        dropped=batch.coverage.dropped,
    )
    incoming = statement.excluded
    db.execute(statement.on_conflict_do_update(
        index_elements=list(table.primary_key.columns),
        set_={
            "seen": table.c.seen + incoming.seen,
            "unresolved": table.c.unresolved + incoming.unresolved,
            "dropped": table.c.dropped + incoming.dropped,
            "last_heartbeat_at": func.greatest(
                table.c.last_heartbeat_at, incoming.last_heartbeat_at,
            ),
        },
    ))


def ingest(db: Session, token: ServiceToken, batch: QueryBatch, now: datetime) -> QueryBatchReceipt:
    _validate_times(batch, now)
    matches_baseline = _check_snapshot(db, token, batch)
    receipt_insert = insert(TelemetryBatch).values(
        org_id=token.org_id, token_id=token.id, batch_id=batch.batch_id,
    )
    receipt = receipt_insert.on_conflict_do_nothing(
        index_elements=list(TelemetryBatch.__table__.primary_key.columns),
    ).returning(TelemetryBatch.batch_id)
    recorded = db.scalar(receipt) is not None
    if recorded:
        scope = {
            "org_id": token.org_id, "project_id": token.project_id,
            "environment_id": token.environment_id, "service_id": token.service_id,
            "version": batch.version, "snapshot_sha256": batch.snapshot_sha256,
        }
        _write_observations(db, scope, batch)
        _write_coverage(db, scope, batch, min(batch.sent_at, now))
    return QueryBatchReceipt(
        batch_id=batch.batch_id, duplicate=not recorded, snapshot_matches_baseline=matches_baseline,
    )
