"""Schedule GitHub PR generations through the existing analysis job pipeline."""

import json
from hashlib import sha256
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.analysis.executable import RECIPES
from app.analysis.rules import RULE_CATALOG_VERSION
from app.core.settings import Settings
from app.db.models import (
    ApprovedFixtureRecipe,
    Environment,
    GitHubBinding,
    GitHubCheckOutbox,
    GitHubDelivery,
    GitHubPRRun,
    Membership,
    Project,
)
from app.domain import inventory, migrations
from app.domain.policy import Permission
from app.integrations.github.client import GitHubClient
from app.integrations.github.pr_inputs import PRRevision, resolve_pr_inputs
from app.integrations.github.repository import Pull, Repository
from app.jobs import submit


class RetryDelivery(Exception):
    """The PR could not be processed against a stable revision."""


def approved_recipe(db: Session, binding: GitHubBinding) -> UUID | None:
    """Only owner-approved, supported recipes in the binding's exact tenant scope qualify."""
    recipes = list(db.scalars(select(ApprovedFixtureRecipe.id).where(
        ApprovedFixtureRecipe.org_id == binding.org_id,
        ApprovedFixtureRecipe.project_id == binding.project_id,
        ApprovedFixtureRecipe.environment_id == binding.environment_id,
        ApprovedFixtureRecipe.recipe_key.in_(RECIPES),
    ).limit(2)))
    return recipes[0] if len(recipes) == 1 else None


def input_key(binding: GitHubBinding, revision: PRRevision, recipe_id: UUID | None = None) -> str:
    document = revision.model_dump(mode="json") | {
        "environment": str(binding.environment_id), "baseline": str(binding.baseline_snapshot_id),
        "directory": binding.sql_directory, "rules": RULE_CATALOG_VERSION,
        "engine": submit.ENGINE_VERSION, "github_policy": 1,
    }
    if recipe_id is not None:
        document["fixture_recipe_id"] = str(recipe_id)
    return sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def lock_pr(db: Session, installation: int, repo: int, number: int) -> None:
    material = f"migrationguard/github/{installation}/{repo}/{number}".encode()
    key = int.from_bytes(sha256(material).digest()[:8], "big", signed=True)
    if not db.scalar(select(func.pg_try_advisory_xact_lock(key))):
        raise RetryDelivery


def _stream(installation: int, repo: int, number: int):
    return select(GitHubPRRun).where(
        GitHubPRRun.installation_id == installation, GitHubPRRun.repository_id == repo,
        GitHubPRRun.pull_number == number,
    )


def active_run(db: Session, installation: int, repo: int, number: int) -> GitHubPRRun | None:
    return db.scalar(_stream(installation, repo, number).where(GitHubPRRun.superseded_at.is_(None)))


def approved_scope(db: Session, settings: Settings, installation: int, repo: int, branch: str,
                   *, lock: bool = False):
    org = settings.github_installation_organizations.get(installation)
    scope = (
        select(GitHubBinding, Environment)
        .join(Environment, Environment.id == GitHubBinding.environment_id)
        .join(Project, Project.id == GitHubBinding.project_id)
        .join(Membership, (Membership.org_id == GitHubBinding.org_id)
              & (Membership.user_id == GitHubBinding.approved_by))
        .where(
            GitHubBinding.org_id == org, GitHubBinding.installation_id == installation,
            GitHubBinding.repository_id == repo, GitHubBinding.base_branch == branch,
            GitHubBinding.baseline_snapshot_id == Environment.baseline_snapshot_id,
            Project.archived_at.is_(None), Environment.archived_at.is_(None),
            Membership.role == "admin",
        )
    )
    if lock:
        scope = scope.with_for_update(of=(GitHubBinding, Environment, Project, Membership))
    return db.execute(scope).one_or_none()


def schedule_current(
    db: Session, settings: Settings, github: GitHubClient,
    installation: int, repo: int, pull: Pull, *, request_id: UUID | None = None,
) -> GitHubPRRun | None:
    """Schedule the verified current revision while the caller owns the PR lock."""
    current = active_run(db, installation, repo, pull.number)
    now = db.scalar(select(func.clock_timestamp()))
    scope = approved_scope(db, settings, installation, repo, pull.base.ref)
    if pull.state != "open" or pull.base.repo is None or pull.base.repo.id != repo or scope is None:
        if current is not None:
            current.superseded_at = now
        return None
    binding, environment = scope
    revision = pull.revision(installation, repo)
    recipe_id = approved_recipe(db, binding)
    key = input_key(binding, revision, recipe_id)
    if current is not None and current.input_key == key and request_id is None:
        current.reconciled_at = now
        return current
    if request_id is not None and db.scalar(
        select(GitHubPRRun.id).where(GitHubPRRun.request_id == request_id),
    ) is not None:
        return current

    approved_by = binding.approved_by
    maximum = settings.max_sql_bytes
    resolved = resolve_pr_inputs(github, binding, environment, revision, max_sql_bytes=maximum)
    if resolved.reason == "pr_revision_changed":
        raise RetryDelivery
    inventory.get_environment_scope(
        db, environment.id, approved_by, write=True, permission=Permission.MANAGE_SETTINGS,
    )
    db.refresh(binding, with_for_update=True)
    db.refresh(environment, with_for_update=True)
    if (
        binding.approved_by != approved_by
        or input_key(binding, revision, approved_recipe(db, binding)) != key
        or binding.baseline_snapshot_id != environment.baseline_snapshot_id
        or (binding.installation_id, binding.repository_id, binding.base_branch)
        != (installation, repo, revision.base_branch) or environment.archived_at is not None
    ):
        raise RetryDelivery

    last = db.scalar(
        _stream(installation, repo, pull.number).order_by(GitHubPRRun.generation.desc()).limit(1),
    )
    generation = 1 if last is None else last.generation + 1
    job = None
    if resolved.status == "ready":
        migration = migrations.store_bundle(
            db, environment, approved_by, source="github", recipe_id=recipe_id,
            max_sql_bytes=maximum,
            files=[(file.path, file.sql) for file in resolved.files],
        )
        job = submit.submit(
            db, migration_id=migration.id, actor_id=approved_by,
            baseline_snapshot_id=binding.baseline_snapshot_id, rerun_generation=generation,
            idempotency_key=None,
            intake_paused=settings.analysis_intake_paused,
        )
    if current is not None:
        current.superseded_at = now
        db.flush()
    run = GitHubPRRun(
        org_id=binding.org_id, project_id=binding.project_id, environment_id=binding.environment_id,
        baseline_snapshot_id=binding.baseline_snapshot_id, installation_id=installation,
        repository_id=repo, pull_number=pull.number, base_branch=revision.base_branch,
        head_sha=revision.head_sha, base_sha=revision.base_sha, input_key=key,
        generation=generation, outcome="scheduled" if job is not None else resolved.status,
        reason=resolved.reason, job_id=job.id if job else None, request_id=request_id,
        reconciled_at=now,
    )
    db.add(run)
    db.flush()
    db.add(GitHubCheckOutbox(run_id=run.id))
    return run


def _rerequest(
    db: Session, settings: Settings, github: GitHubClient, remote: Repository,
    delivery: GitHubDelivery,
) -> None:
    login = delivery.context.get("sender_login")
    if not isinstance(login, str):
        return
    check = remote.check(delivery.context["check_run_id"])
    if check.external_id is None or check.head_sha != delivery.context["head_sha"]:
        return
    try:
        run_id = UUID(check.external_id)
    except ValueError:
        return
    run = db.get(GitHubPRRun, run_id)
    if run is None or (run.installation_id, run.repository_id) != (
        delivery.installation_id, delivery.repository_id,
    ):
        return
    lock_pr(db, run.installation_id, run.repository_id, run.pull_number)
    db.refresh(run)
    if run.superseded_at is not None or not check.belongs_to(github.app_id, run.id, run.head_sha):
        return
    if run.check_run_id != check.id or not remote.may_rerequest(login):
        return
    pull = remote.pull(run.pull_number)
    if (pull.state, pull.head.sha, pull.base.sha, pull.base.ref) == (
        "open", run.head_sha, run.base_sha, run.base_branch,
    ):
        schedule_current(
            db, settings, github, delivery.installation_id, delivery.repository_id, pull,
            request_id=delivery.id,
        )


def handle_delivery(
    db: Session, settings: Settings, github: GitHubClient, remote: Repository,
    delivery: GitHubDelivery,
) -> None:
    if delivery.event == "check_run":
        _rerequest(db, settings, github, remote, delivery)
        return
    context = delivery.context
    number = context["pull_request_number"]
    lock_pr(db, delivery.installation_id, delivery.repository_id, number)
    pull = remote.pull(number)
    expected_state = "closed" if delivery.action == "closed" else "open"
    if (pull.state, pull.head.sha, pull.base.sha, pull.base.ref) != (
        expected_state, context["head_sha"], context["base_sha"], context["base_ref"],
    ):
        return
    schedule_current(db, settings, github, delivery.installation_id, delivery.repository_id, pull)
