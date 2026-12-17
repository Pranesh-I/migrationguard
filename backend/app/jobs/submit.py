"""Freeze an analysis request and enqueue it in the caller's transaction."""

import json
from hashlib import sha256
from uuid import UUID

import sqlglot
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.analysis.rules import RULE_CATALOG_VERSION
from app.core.errors import ApiError
from app.db.models import (
    AnalysisEvidenceSnapshot,
    AnalysisJob,
    ApprovedFixtureRecipe,
    Migration,
    OutboxEvent,
)
from app.domain import audit, inventory, migrations
from app.domain.policy import Permission
from app.telemetry import coverage

ENGINE_VERSION = f"analysis-v1/sqlglot-{sqlglot.__version__}"
MAX_EVIDENCE_ITEMS = 5000
MAX_EVIDENCE_BYTES = 4 * 1024 * 1024
_IDEMPOTENCY_CONSTRAINT = "uq_analysis_jobs_scope_idempotency"


def _canonical_json(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def retryable_conflict(error: DBAPIError) -> bool:
    original = error.orig
    return getattr(original, "sqlstate", None) == "40001" or (
        getattr(original, "sqlstate", None) == "23505"
        and getattr(getattr(original, "diag", None), "constraint_name", None)
        == _IDEMPOTENCY_CONSTRAINT
    )


def _replay(
    db: Session,
    scope: dict,
    idempotency_key: str,
    migration_id: UUID,
    requested_baseline: str | None,
    rerun_generation: int,
) -> AnalysisJob | None:
    existing = db.execute(
        select(
            AnalysisJob,
            AnalysisEvidenceSnapshot.migration_id,
            AnalysisEvidenceSnapshot.evidence["requested_baseline_snapshot_id"].astext,
        )
        .join(
            AnalysisEvidenceSnapshot,
            AnalysisEvidenceSnapshot.id == AnalysisJob.evidence_snapshot_id,
        )
        .where(
            AnalysisJob.org_id == scope["org_id"],
            AnalysisJob.project_id == scope["project_id"],
            AnalysisJob.environment_id == scope["environment_id"],
            AnalysisJob.idempotency_key == idempotency_key,
        )
    ).one_or_none()
    if existing is None:
        return None
    job, original_migration, original_baseline = existing
    if (
        original_migration != migration_id
        or original_baseline != requested_baseline
        or job.rerun_generation != rerun_generation
    ):
        raise ApiError(
            409,
            "idempotency_conflict",
            "Idempotency-Key was used for a different analysis",
        )
    return job


def _fixture_revision(db: Session, recipe_id: UUID | None) -> dict | None:
    if recipe_id is None:
        return None
    # Approved recipes are immutable. The key identifies the versioned recipe at submission.
    recipe = db.get(ApprovedFixtureRecipe, recipe_id)
    if recipe is None:
        raise ApiError(409, "fixture_unavailable", "The approved fixture is unavailable")
    return {"recipe_id": str(recipe.id), "recipe_key": recipe.recipe_key}


def _evidence_size_error() -> ApiError:
    return ApiError(
        409,
        "analysis_evidence_too_large",
        "Too much evidence to freeze in one analysis",
    )


def submit(
    db: Session,
    *,
    migration_id: UUID,
    actor_id: UUID,
    baseline_snapshot_id: UUID | None,
    rerun_generation: int,
    idempotency_key: str | None,
    intake_paused: bool = False,
) -> AnalysisJob:
    """Resolve one consistent snapshot of inputs in a repeatable-read transaction."""
    migration = migrations.get_bundle(db, migration_id, actor_id)
    project, environment = inventory.get_environment_scope(
        db,
        migration.environment_id,
        actor_id,
        write=True,
        permission=Permission.ANALYZE,
    )
    migration = db.scalar(
        select(Migration)
        .where(Migration.id == migration_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if migration.inputs_expired_at is not None:
        raise ApiError(409, "inputs_expired", "Submitted SQL has expired; upload a new bundle")
    scope = {
        "org_id": environment.org_id,
        "project_id": environment.project_id,
        "environment_id": environment.id,
    }
    requested_baseline = str(baseline_snapshot_id) if baseline_snapshot_id is not None else None
    if idempotency_key is not None:
        existing = _replay(
            db,
            scope,
            idempotency_key,
            migration.id,
            requested_baseline,
            rerun_generation,
        )
        if existing is not None:
            return existing

    inventory.require_active(project, environment)
    if intake_paused:
        raise ApiError(503, "analysis_intake_paused", "Analysis intake is paused", retry_after=60)
    if baseline_snapshot_id is None and environment.baseline_snapshot_id is None:
        raise ApiError(409, "baseline_required", "Select a baseline before submitting an analysis")
    cutoff = db.scalar(select(func.statement_timestamp()))
    captured = coverage.explore(
        db,
        environment,
        cutoff,
        coverage.EvidenceFilters(),
        limit=MAX_EVIDENCE_ITEMS,
        cursor=None,
        pinned_snapshot_id=baseline_snapshot_id,
        use_current_baseline=True,
    )
    if captured.baseline_snapshot_id is None:
        raise ApiError(409, "baseline_required", "Select a baseline for the current target")
    if captured.next_cursor is not None:
        raise _evidence_size_error()

    fixture = _fixture_revision(db, migration.recipe_id)
    fixture_sha256 = sha256(_canonical_json(fixture)).hexdigest() if fixture is not None else None
    document = captured.model_dump(mode="json", exclude={"next_cursor"}) | {
        "format_version": 1,
        "requested_baseline_snapshot_id": requested_baseline,
        "target_key": environment.target_key,
        "allowed_schemas": sorted(environment.allowed_schemas),
        "fixture_revision": fixture,
    }
    encoded = _canonical_json(document)
    if len(encoded) > MAX_EVIDENCE_BYTES:
        raise _evidence_size_error()

    frozen = AnalysisEvidenceSnapshot(
        **scope,
        migration_id=migration.id,
        baseline_id=captured.baseline_snapshot_id,
        cutoff_at=cutoff,
        sha256=sha256(encoded).hexdigest(),
        fixture_sha256=fixture_sha256,
        rules_version=RULE_CATALOG_VERSION,
        engine_version=ENGINE_VERSION,
        evidence=document,
    )
    db.add(frozen)
    db.flush()
    input_key = sha256(
        _canonical_json(
            {
                "environment_id": str(environment.id),
                "migration_sha256": migration.sha256,
                "baseline_snapshot_id": str(frozen.baseline_id),
                "baseline_sha256": captured.baseline_sha256,
                "fixture_sha256": frozen.fixture_sha256,
                "evidence_sha256": frozen.sha256,
                "rules_version": frozen.rules_version,
                "engine_version": frozen.engine_version,
                "rerun_generation": rerun_generation,
            }
        )
    ).hexdigest()
    job = AnalysisJob(
        **scope,
        evidence_snapshot_id=frozen.id,
        requested_by=actor_id,
        input_key=input_key,
        idempotency_key=idempotency_key,
        rerun_generation=rerun_generation,
    )
    db.add(job)
    db.flush()
    db.add(OutboxEvent(job_id=job.id, kind="ANALYSIS_QUEUED"))
    audit.record(
        db,
        action=audit.Action.ANALYSIS_SUBMITTED,
        target=audit.Target.ANALYSIS_JOB,
        target_id=job.id,
        org_id=job.org_id,
        actor_id=actor_id,
    )
    return job
