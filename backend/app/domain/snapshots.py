"""Organization-scoped schema history and baseline selection."""

import json
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.analysis.schema import ManifestError, canonicalize_manifest
from app.core.errors import ApiError
from app.db.models import Environment, Membership, SchemaSnapshot
from app.domain import audit, inventory
from app.domain.policy import Permission, allows


def _check_schema_scope(environment: Environment, manifest: dict) -> None:
    if not {schema["name"] for schema in manifest["schemas"]}.issubset(environment.allowed_schemas):
        raise ApiError(422, "schema_not_allowed", "Snapshot schema is outside the allowlist")


def import_manifest(
    db: Session, environment: Environment, user_id: UUID, raw: bytes,
) -> SchemaSnapshot:
    try:
        canonical = canonicalize_manifest(raw)
    except ManifestError as error:
        raise ApiError(422, "invalid_manifest", str(error)) from None
    manifest = json.loads(canonical.canonical_bytes)
    _check_schema_scope(environment, manifest)
    row = SchemaSnapshot(
        org_id=environment.org_id, project_id=environment.project_id,
        environment_id=environment.id, imported_by=user_id,
        source="collector", target_key=environment.target_key,
        sha256=canonical.sha256, manifest=manifest,
    )
    db.add(row)
    db.flush()
    audit.record(db, action=audit.Action.SNAPSHOT_IMPORTED, target=audit.Target.SNAPSHOT,
                 target_id=row.id, org_id=row.org_id, actor_id=user_id)
    return row


def for_environment(environment: Environment) -> Select[tuple[SchemaSnapshot]]:
    return select(SchemaSnapshot).where(
        SchemaSnapshot.org_id == environment.org_id,
        SchemaSnapshot.project_id == environment.project_id,
        SchemaSnapshot.environment_id == environment.id,
    )


def get_snapshot(db: Session, snapshot_id: UUID, user_id: UUID) -> SchemaSnapshot:
    row = db.execute(
        select(SchemaSnapshot, Membership.role)
        .join(Membership, Membership.org_id == SchemaSnapshot.org_id)
        .where(SchemaSnapshot.id == snapshot_id, Membership.user_id == user_id)
    ).first()
    if row is None:
        raise ApiError(404, "not_found", "Snapshot not found")
    snapshot, role = row
    if not allows(role, Permission.VIEW):
        raise ApiError(403, "forbidden", "Your role does not allow this action")
    return snapshot


def get_comparison_snapshot(
    db: Session, baseline: SchemaSnapshot, candidate_id: UUID,
) -> SchemaSnapshot:
    candidate = db.scalar(select(SchemaSnapshot).where(
        SchemaSnapshot.id == candidate_id,
        SchemaSnapshot.org_id == baseline.org_id,
        SchemaSnapshot.project_id == baseline.project_id,
        SchemaSnapshot.environment_id == baseline.environment_id,
    ))
    if candidate is None:
        raise ApiError(404, "not_found", "Snapshot not found")
    return candidate


def select_baseline(
    db: Session, environment: Environment, snapshot_id: UUID, user_id: UUID,
) -> SchemaSnapshot:
    row = inventory.required(db.scalar(
        for_environment(environment).where(SchemaSnapshot.id == snapshot_id),
    ))
    _check_schema_scope(environment, row.manifest)
    previous = environment.baseline_snapshot_id
    if previous != row.id:
        environment.baseline_snapshot_id = row.id
        audit.record_baseline_selection(
            db, org_id=environment.org_id, actor_id=user_id, environment_id=environment.id,
            snapshot_id=row.id, previous_snapshot_id=previous,
        )
    return row
