"""Authenticate runners and allocate and settle fenced rehearsal leases."""

import json
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.analysis.executable import PROFILE, RECIPES, assess_execution
from app.api.schemas.internal_runner import (
    MAX_LEASE_BYTES,
    LeaseFile,
    ResultSubmission,
    SandboxLease,
)
from app.core.errors import ApiError
from app.core.security import valid_token
from app.db.models import AnalysisJob, Environment, Project, RunnerCredential, SandboxRun
from app.domain import inventory
from app.jobs.pipeline import InvalidAnalysisInputs, load_inputs

TOKEN_PREFIX = "mg_runner_"
LEASE_TTL = timedelta(seconds=PROFILE.wall_timeout_seconds + 15)
GUEST_BUDGET = timedelta(seconds=PROFILE.wall_timeout_seconds)


def issue(db: Session, environment_id: UUID, actor_id: UUID) -> tuple[RunnerCredential, str]:
    project, environment = inventory.get_environment_scope(db, environment_id, actor_id, write=True)
    inventory.require_active(project, environment)
    secret = TOKEN_PREFIX + token_urlsafe(32)
    row = RunnerCredential(
        org_id=project.org_id, project_id=project.id, environment_id=environment.id,
        token_hash=sha256(secret.encode("ascii")).hexdigest(),
    )
    db.add(row)
    db.flush()
    return row, secret


def revoke(db: Session, environment_id: UUID, credential_id: UUID, actor_id: UUID) -> None:
    project, environment = inventory.get_environment_scope(db, environment_id, actor_id, write=True)
    row = db.scalar(select(RunnerCredential).where(
        RunnerCredential.id == credential_id, RunnerCredential.environment_id == environment.id,
        RunnerCredential.project_id == project.id, RunnerCredential.org_id == project.org_id,
    ).with_for_update())
    if row is None:
        raise ApiError(404, "not_found", "Runner credential not found")
    if row.revoked_at is None:
        row.revoked_at = db.scalar(select(func.clock_timestamp()))


def authenticate(db: Session, secret: str | None) -> RunnerCredential:
    if secret and secret.startswith(TOKEN_PREFIX) and valid_token(secret[len(TOKEN_PREFIX):]):
        row = db.scalar(select(RunnerCredential)
            .join(Environment, Environment.id == RunnerCredential.environment_id)
            .join(Project, Project.id == RunnerCredential.project_id)
            .where(
                RunnerCredential.token_hash == sha256(secret.encode("ascii")).hexdigest(),
                RunnerCredential.revoked_at.is_(None),
                Environment.archived_at.is_(None), Project.archived_at.is_(None),
            )
            # Serialize claims per credential and fence them against revocation.
            .with_for_update(of=RunnerCredential))
        if row is not None:
            return row
    raise ApiError(401, "invalid_runner_token", "Invalid runner token")


def _scope(credential: RunnerCredential):
    return (
        AnalysisJob.org_id == credential.org_id, AnalysisJob.project_id == credential.project_id,
        AnalysisJob.environment_id == credential.environment_id,
    )


def _prepare_lease(
    db: Session, job: AnalysisJob, run: SandboxRun, image_digest: str,
) -> SandboxLease | str:
    try:
        inputs = load_inputs(db, job.id)
    except InvalidAnalysisInputs:
        return "invalid_frozen_input"
    fixture_key = inputs.fixture.recipe_key if inputs.fixture else ""
    recipe = RECIPES.get(fixture_key)
    if recipe is None:
        return "unapproved_fixture"
    decision = assess_execution(
        inputs.files, inputs.baseline, profile_name=PROFILE.name, fixture_key=fixture_key,
        bootstrap_sha256=recipe.bootstrap_sha256, baseline_sha256=inputs.evidence.baseline_sha256,
        image_digest=image_digest, approved_image_digest=image_digest,
    )
    if decision.decision != "ELIGIBLE":
        return decision.reason or "unsupported_execution_ast"
    now = db.scalar(select(func.clock_timestamp()))
    return SandboxLease(
        sandbox_run_id=run.id, job_id=job.id, environment_id=job.environment_id,
        attempt=run.attempt, lease_id=uuid4(),
        expires_at=min(job.lease_expires_at, now + LEASE_TTL),
        profile=PROFILE.name, image_digest=image_digest, fixture_key=fixture_key,
        bootstrap_sha256=recipe.bootstrap_sha256, baseline_sha256=inputs.evidence.baseline_sha256,
        baseline=inputs.baseline, files=[LeaseFile.model_validate(file) for file in inputs.files],
    )


def claim(db: Session, credential: RunnerCredential, image_digest: str) -> bytes | None:
    if db.scalar(select(SandboxRun.id).where(
        SandboxRun.runner_credential_id == credential.id, SandboxRun.status == "RUNNING",
        SandboxRun.lease_expires_at > func.clock_timestamp(),
    ).limit(1)) is not None:
        return None

    # All broker mutations lock the job before its sandbox so changes to the job attempt serialize.
    row = db.execute(select(AnalysisJob, SandboxRun)
        .join(SandboxRun, SandboxRun.job_id == AnalysisJob.id)
        .where(
            *_scope(credential), SandboxRun.status == "QUEUED",
            SandboxRun.attempt == AnalysisJob.attempt, AnalysisJob.state == "RUNNING",
            AnalysisJob.lease_expires_at > func.clock_timestamp() + GUEST_BUDGET,
        )
        .order_by(SandboxRun.created_at, SandboxRun.id).limit(1)
        .with_for_update(of=(AnalysisJob, SandboxRun), skip_locked=True)).one_or_none()
    if row is None:
        return None
    job, run = row
    lease = _prepare_lease(db, job, run, image_digest)
    payload = lease.model_dump_json().encode() if isinstance(lease, SandboxLease) else b""
    now = db.scalar(select(func.clock_timestamp()))
    if job.lease_expires_at <= now:
        return None
    if isinstance(lease, SandboxLease) and len(payload) <= MAX_LEASE_BYTES:
        if lease.expires_at < now + GUEST_BUDGET:
            return None
        run.status, run.started_at = "RUNNING", now
        run.runner_credential_id, run.lease_id = credential.id, lease.lease_id
        run.lease_expires_at = lease.expires_at
        return payload

    reason = lease if isinstance(lease, str) else "lease_payload_limit"
    run.status, run.finished_at = "ERROR", now
    run.result = {"decision": "REVIEW", "reason": reason}
    return None


def record_result(
    db: Session, credential: RunnerCredential, run_id: UUID, body: ResultSubmission,
) -> str:
    job = db.scalar(select(AnalysisJob).join(SandboxRun, SandboxRun.job_id == AnalysisJob.id)
        .where(*_scope(credential), SandboxRun.id == run_id).with_for_update(of=AnalysisJob))
    if job is None:
        raise ApiError(404, "not_found", "Sandbox run not found")
    run = db.scalar(select(SandboxRun).where(SandboxRun.id == run_id).with_for_update())
    if run is None or run.runner_credential_id != credential.id:
        raise ApiError(404, "not_found", "Sandbox run not found")
    if (body.lease_id != run.lease_id or body.job_id != job.id
            or body.attempt != run.attempt or run.attempt != job.attempt or job.state == "QUEUED"):
        raise ApiError(409, "stale_runner_lease", "Runner lease is stale")
    document = body.result.model_dump(mode="json", exclude_none=True)
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    digest = sha256(encoded).hexdigest()
    if run.result_sha256 is not None:
        if run.result_sha256 != digest:
            raise ApiError(409, "runner_result_conflict", "Runner result conflicts with receipt")
        return digest
    now = db.scalar(select(func.clock_timestamp()))
    if (run.status != "RUNNING" or job.state != "RUNNING"
            or min(run.lease_expires_at, job.lease_expires_at) <= now):
        raise ApiError(409, "stale_runner_lease", "Runner lease is stale")
    run.status, run.finished_at = body.result.status, now
    run.result, run.result_sha256 = document, digest
    return digest
