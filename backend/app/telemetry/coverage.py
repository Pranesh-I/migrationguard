"""Resolve runtime evidence and coverage for a scoped analysis cutoff."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from sqlalchemy import Text, Uuid, cast, func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.api.schemas.dependencies import (
    CoverageReason,
    CoverageSummary,
    DeclaredEvidence,
    DependencyExplorer,
    EvidenceStatus,
    ObservedDependency,
    VersionCoverage,
)
from app.core.errors import ApiError
from app.core.pagination import decode_cursor, encode_cursor
from app.db.models import (
    AuditEvent,
    CoverageBucket,
    DeclaredDependency,
    Deployment,
    Environment,
    ObservationBucket,
    SchemaSnapshot,
)
from app.domain import audit

OBSERVATION_DAYS = 14
HEARTBEAT_MAX_AGE = timedelta(hours=24)
VersionKey = tuple[UUID, str]


@dataclass(frozen=True)
class EvidenceFilters:
    service_id: UUID | None = None
    version: str | None = None
    schema_name: str | None = None
    table_name: str | None = None
    column_name: str | None = None


def _scope(model, environment: Environment):
    return (
        model.org_id == environment.org_id, model.project_id == environment.project_id,
        model.environment_id == environment.id,
    )


def _version_filters(model, filters: EvidenceFilters):
    return tuple(
        column == value
        for column, value in (
            (model.service_id, filters.service_id), (model.version, filters.version),
        )
        if value is not None
    )


def _object_filters(model, filters: EvidenceFilters):
    return tuple(
        column == value
        for column, value in (
            (model.schema_name, filters.schema_name), (model.table_name, filters.table_name),
            (model.column_name, filters.column_name),
        )
        if value is not None
    )


def _baseline(
    db: Session, environment: Environment, cutoff: datetime, pinned_snapshot_id: UUID | None,
    *, use_current_baseline: bool,
) -> tuple[UUID, str] | None:
    if pinned_snapshot_id is not None:
        selected_id = pinned_snapshot_id
    elif use_current_baseline:
        selected_id = environment.baseline_snapshot_id
    else:
        # Selection is mutable, so the historical cutoff must use the recorded selection event.
        selected = db.scalar(select(AuditEvent.details["snapshot_id"].astext).where(
            AuditEvent.org_id == environment.org_id, AuditEvent.target_id == str(environment.id),
            AuditEvent.target_type == audit.Target.ENVIRONMENT,
            AuditEvent.action == audit.Action.BASELINE_SELECTED,
            AuditEvent.created_at <= cutoff,
        ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(1))
        selected_id = UUID(selected) if selected is not None else None
    if selected_id is None:
        return None
    snapshot = db.execute(select(SchemaSnapshot.id, SchemaSnapshot.sha256).where(
        *_scope(SchemaSnapshot, environment), SchemaSnapshot.id == selected_id,
        SchemaSnapshot.target_key == environment.target_key, SchemaSnapshot.created_at <= cutoff,
    )).one_or_none()
    if snapshot is None and pinned_snapshot_id is not None:
        raise ApiError(404, "not_found", "Snapshot not found for this analysis cutoff")
    return tuple(snapshot) if snapshot is not None else None


def _inventory(
    db: Session, environment: Environment, cutoff: datetime, filters: EvidenceFilters,
) -> dict[VersionKey, datetime | None]:
    active_since = func.min(Deployment.started_at).filter(
        or_(Deployment.ended_at.is_(None), Deployment.ended_at > cutoff)
    )
    rows = db.execute(select(Deployment.service_id, Deployment.version, active_since).where(
        *_scope(Deployment, environment), *_version_filters(Deployment, filters),
        Deployment.started_at <= cutoff,
    ).group_by(Deployment.service_id, Deployment.version))
    # An absent pair is unregistered. A present pair with no active start is retired.
    return {(service_id, version): start for service_id, version, start in rows}


def _version_coverage(
    key: VersionKey, active_since: datetime | None, rows: list[CoverageBucket],
    cutoff: datetime, baseline_sha256: str | None, *, cutoff_overlap: bool,
) -> VersionCoverage:
    reasons: set[CoverageReason] = set()
    if active_since is None:
        reasons.add("missing_inventory")
    if baseline_sha256 is None:
        reasons.add("missing_baseline")
    if cutoff_overlap:
        reasons.add("cutoff_overlap")
    last_heartbeat = None
    seen = unresolved = dropped = 0
    for row in rows:
        heartbeat = row.last_heartbeat_at
        if heartbeat is None or (active_since is not None and heartbeat < active_since):
            continue
        if heartbeat > cutoff:
            # A daily aggregate cannot be split when later events share its bucket.
            reasons.add("cutoff_overlap")
            continue
        if baseline_sha256 is not None and row.snapshot_sha256 != baseline_sha256:
            reasons.add("snapshot_mismatch")
        if row.snapshot_sha256 == baseline_sha256 and (
            last_heartbeat is None or heartbeat > last_heartbeat
        ):
            last_heartbeat = heartbeat
        seen += row.seen
        unresolved += row.unresolved
        dropped += row.dropped
    if baseline_sha256 is not None:
        if last_heartbeat is None:
            reasons.add("missing_heartbeat")
        elif cutoff - last_heartbeat > HEARTBEAT_MAX_AGE:
            reasons.add("stale_heartbeat")
    if unresolved:
        reasons.add("unresolved_queries")
    if dropped:
        reasons.add("dropped_queries")
    return VersionCoverage(
        service_id=key[0], version=key[1], active_since=active_since,
        last_heartbeat_at=last_heartbeat,
        status="UNKNOWN" if reasons else "OBSERVED", reasons=sorted(reasons),
        seen=seen, unresolved=unresolved, dropped=dropped,
    )


def _summarize(
    db: Session, environment: Environment, filters: EvidenceFilters,
    inventory: dict[VersionKey, datetime | None], cutoff: datetime, window_day: date,
    baseline_sha256: str | None,
) -> CoverageSummary:
    by_version = defaultdict(list)
    rows = db.scalars(select(CoverageBucket).where(
        *_scope(CoverageBucket, environment), *_version_filters(CoverageBucket, filters),
        CoverageBucket.day.between(window_day, cutoff.date()),
    ))
    for row in rows:
        key = (row.service_id, row.version)
        if key not in inventory or inventory[key] is not None:
            by_version[key].append(row)
    active = {key for key, start in inventory.items() if start is not None}
    observation = ObservationBucket
    overlap = db.execute(select(observation.service_id, observation.version).where(
        *_scope(observation, environment), *_version_filters(observation, filters),
        *_object_filters(observation, filters), observation.day == cutoff.date(),
        observation.first_observed_at <= cutoff, observation.last_observed_at > cutoff,
    ).distinct())
    relevant_overlap = {
        (service_id, version) for service_id, version in overlap
        if (service_id, version) in active or (service_id, version) not in inventory
    }
    versions = [
        _version_coverage(
            key, inventory.get(key), by_version[key], cutoff, baseline_sha256,
            cutoff_overlap=key in relevant_overlap,
        )
        for key in sorted(active | by_version.keys() | relevant_overlap)
    ]
    reasons: set[CoverageReason] = {reason for version in versions for reason in version.reasons}
    if not active:
        reasons.add("missing_inventory")
    if baseline_sha256 is None:
        reasons.add("missing_baseline")
    return CoverageSummary(
        status="UNKNOWN" if reasons else "OBSERVED", reasons=sorted(reasons), versions=versions,
    )


def _observed_evidence(
    row: ObservationBucket, inventory: dict[VersionKey, datetime | None],
    cutoff: datetime, window_day: date, baseline_sha256: str | None,
) -> ObservedDependency:
    key = (row.service_id, row.version)
    start = inventory.get(key)
    status: EvidenceStatus = "current"
    reason = None
    split_cutoff = row.last_observed_at > cutoff
    if split_cutoff:
        status, reason = "uncertain", "cutoff_overlap"
    elif row.day < window_day:
        status, reason = "historical", "outside_observation_window"
    elif key in inventory and start is None:
        status, reason = "historical", "retired_version"
    elif start is None:
        status, reason = "uncertain", "missing_inventory"
    elif row.last_observed_at < start:
        status, reason = "historical", "before_active_deployment"
    elif row.first_observed_at < start:
        status, reason = "uncertain", "deployment_overlap"
    elif baseline_sha256 is None:
        status, reason = "uncertain", "missing_baseline"
    elif row.snapshot_sha256 != baseline_sha256:
        status, reason = "uncertain", "snapshot_mismatch"
    return ObservedDependency(
        service_id=row.service_id, version=row.version, schema_name=row.schema_name,
        table_name=row.table_name, column_name=row.column_name or None,
        snapshot_sha256=row.snapshot_sha256,
        operation=row.operation, kind=row.kind, status=status, reason=reason,
        first_observed_at=row.first_observed_at,
        last_observed_at=None if split_cutoff else row.last_observed_at,
        count=None if split_cutoff else row.count,
    )


def _declared_evidence(
    row: DeclaredDependency, inventory: dict[VersionKey, datetime | None], cutoff: datetime,
) -> DeclaredEvidence:
    key = (row.service_id, row.version)
    status: EvidenceStatus = "current"
    reason = None
    if row.expires_at <= cutoff:
        status, reason = "historical", "declaration_expired"
    elif key not in inventory:
        status, reason = "uncertain", "missing_inventory"
    elif inventory[key] is None:
        status, reason = "historical", "retired_version"
    return DeclaredEvidence(
        id=row.id, service_id=row.service_id, version=row.version, schema_name=row.schema_name,
        table_name=row.table_name, column_name=row.column_name, declared_by=row.declared_by,
        created_at=row.created_at, expires_at=row.expires_at, provenance=row.provenance,
        status=status, reason=reason,
    )


def _query_page(db: Session, query, timestamp, identifier, limit: int, boundary):
    if boundary is not None:
        query = query.where(tuple_(timestamp, identifier) < boundary)
    return db.execute(query.order_by(timestamp.desc(), identifier.desc()).limit(limit + 1))


def _evidence_page(
    db: Session, environment: Environment, filters: EvidenceFilters,
    cutoff: datetime, limit: int, cursor: str | None,
):
    boundary = decode_cursor(cursor) if cursor is not None else None
    observed = ObservationBucket
    declared = DeclaredDependency
    # Observations have a composite key. Derive its stable cursor ID without changing storage.
    observed_id = cast(func.md5(cast(func.jsonb_build_array(
        observed.service_id, observed.version, observed.day, observed.snapshot_sha256,
        observed.schema_name, observed.table_name, observed.column_name,
        observed.operation, observed.kind,
    ), Text)), Uuid)
    observed_query = select(observed, observed_id).where(
        *_scope(observed, environment), *_version_filters(observed, filters),
        *_object_filters(observed, filters), observed.first_observed_at <= cutoff,
    )
    declared_query = select(declared, declared.id).where(
        *_scope(declared, environment), *_version_filters(declared, filters),
        *_object_filters(declared, filters), declared.created_at <= cutoff,
    )
    rows = [(row.first_observed_at, row_id, row) for row, row_id in _query_page(
        db, observed_query, observed.first_observed_at, observed_id, limit, boundary,
    )]
    rows.extend((row.created_at, row_id, row) for row, row_id in _query_page(
        db, declared_query, declared.created_at, declared.id, limit, boundary,
    ))
    rows.sort(key=lambda item: (item[0], item[1]), reverse=True)
    next_cursor = encode_cursor(*rows[limit - 1][:2]) if len(rows) > limit else None
    return [row for _, _, row in rows[:limit]], next_cursor


def explore(
    db: Session, environment: Environment, cutoff: datetime, filters: EvidenceFilters, *,
    limit: int, cursor: str | None, pinned_snapshot_id: UUID | None = None,
    use_current_baseline: bool = False,
) -> DependencyExplorer:
    cutoff = cutoff.astimezone(UTC)
    window_day = date.fromordinal(max(1, cutoff.date().toordinal() - OBSERVATION_DAYS + 1))
    baseline_id, baseline_sha256 = _baseline(
        db, environment, cutoff, pinned_snapshot_id, use_current_baseline=use_current_baseline,
    ) or (None, None)
    inventory = _inventory(db, environment, cutoff, filters)
    rows, next_cursor = _evidence_page(db, environment, filters, cutoff, limit, cursor)
    return DependencyExplorer(
        evidence_as_of=cutoff, baseline_snapshot_id=baseline_id, baseline_sha256=baseline_sha256,
        window_started_at=datetime.combine(window_day, time.min, tzinfo=UTC),
        coverage=_summarize(
            db, environment, filters, inventory, cutoff, window_day, baseline_sha256,
        ),
        items=[
            _observed_evidence(row, inventory, cutoff, window_day, baseline_sha256)
            if isinstance(row, ObservationBucket) else _declared_evidence(row, inventory, cutoff)
            for row in rows
        ],
        next_cursor=next_cursor,
    )
