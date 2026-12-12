"""Process GitHub inbox work and recover missed PR deliveries."""

import logging
import ssl
from datetime import timedelta
from signal import SIGINT, SIGTERM, signal
from threading import Event
from time import monotonic

import httpx
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import DBAPIError

from app.core.errors import ApiError
from app.core.settings import Settings, postgres_url
from app.db.models import GitHubBinding, GitHubDelivery, GitHubDeliveryOutbox, GitHubPRRun
from app.db.session import Database
from app.integrations.github import events
from app.integrations.github.client import GitHubClient
from app.integrations.github.pr_inputs import resolve_pr_inputs
from app.integrations.github.repository import PAGE_SIZE, open_repository

logger = logging.getLogger(__name__)
RETRY_DELAY = timedelta(seconds=30)
SCAN_INTERVAL = timedelta(seconds=30)


def _begin(db):
    db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
    return db.scalar(select(func.clock_timestamp()))


def consume_once(database: Database, settings: Settings, github: GitHubClient) -> bool:
    with database.session() as db:
        now = _begin(db)
        result = db.execute(
            select(GitHubDeliveryOutbox, GitHubDelivery)
            .join(GitHubDelivery, GitHubDelivery.id == GitHubDeliveryOutbox.delivery_id)
            .where(
                GitHubDeliveryOutbox.processed_at.is_(None),
                or_(GitHubDeliveryOutbox.retry_after.is_(None),
                    GitHubDeliveryOutbox.retry_after <= now),
            )
            .order_by(GitHubDeliveryOutbox.created_at, GitHubDeliveryOutbox.delivery_id)
            .limit(1).with_for_update(of=GitHubDeliveryOutbox, skip_locked=True)
        ).one_or_none()
        if result is None:
            return False
        outbox, delivery = result
        org = settings.github_installation_organizations.get(delivery.installation_id)
        mapped = db.scalar(select(GitHubBinding.environment_id).where(
            GitHubBinding.org_id == org, GitHubBinding.installation_id == delivery.installation_id,
            GitHubBinding.repository_id == delivery.repository_id,
        ).limit(1))
        if mapped is not None:
            try:
                with db.begin_nested(), open_repository(
                    github, delivery.installation_id, delivery.repository_id,
                    checks="read" if delivery.event == "check_run" else None,
                ) as remote:
                    events.handle_delivery(db, settings, github, remote, delivery)
            except events.RetryDelivery:
                outbox.retry_after = now + RETRY_DELAY
                return True
            except ApiError as error:
                if error.status_code >= 500:
                    outbox.retry_after = now + RETRY_DELAY
                    return True
                logger.info(
                    "github_delivery_skipped delivery_id=%s code=%s", delivery.id, error.code,
                )
        outbox.processed_at = now
        outbox.retry_after = None
        return True


def reconcile_once(database: Database, settings: Settings, github: GitHubClient) -> bool:
    """Scan one page of open PRs for the least recently scanned approved binding."""
    installations = settings.github_installation_organizations
    with database.session() as db:
        now = _begin(db)
        binding = db.scalar(
            select(GitHubBinding)
            .where(GitHubBinding.installation_id.in_(installations),
                   or_(GitHubBinding.scanned_at.is_(None),
                       GitHubBinding.scanned_at <= now - SCAN_INTERVAL))
            .order_by(GitHubBinding.scanned_at.asc().nulls_first(), GitHubBinding.environment_id)
            .limit(1).with_for_update(skip_locked=True)
        )
        if binding is None:
            return False
        binding.scanned_at = now
        installation, repo, branch = (
            binding.installation_id, binding.repository_id, binding.base_branch,
        )
        if events.approved_scope(db, settings, installation, repo, branch) is None:
            return True
        try:
            with open_repository(github, installation, repo) as remote:
                pulls = remote.open_pulls(branch, binding.scan_page)
                for candidate in pulls:
                    try:
                        with db.begin_nested():
                            events.lock_pr(db, installation, repo, candidate.number)
                            current = remote.pull(candidate.number)
                            events.schedule_current(
                                db, settings, github, installation, repo, current,
                            )
                    except events.RetryDelivery:
                        continue
                    except ApiError as error:
                        logger.info("github_pr_scan_deferred pull_number=%s code=%s",
                                    candidate.number, error.code)
                binding.scan_page = binding.scan_page + 1 if len(pulls) == PAGE_SIZE else 1
        except ApiError as error:
            logger.info("github_scan_deferred environment_id=%s code=%s",
                        binding.environment_id, error.code)
        return True


def reconcile_active_once(database: Database, settings: Settings, github: GitHubClient) -> bool:
    """Find missed closes and retargeting for PRs already known to MigrationGuard."""
    with database.session() as db:
        now = _begin(db)
        run = db.scalar(
            select(GitHubPRRun)
            .where(GitHubPRRun.superseded_at.is_(None),
                   GitHubPRRun.reconciled_at <= now - SCAN_INTERVAL)
            .order_by(GitHubPRRun.reconciled_at, GitHubPRRun.id).limit(1)
        )
        if run is None:
            return False
        installation, repo = run.installation_id, run.repository_id
        events.lock_pr(db, installation, repo, run.pull_number)
        db.refresh(run, with_for_update=True)
        if run.superseded_at is not None:
            return True
        run.reconciled_at = now
        if events.approved_scope(db, settings, installation, repo, run.base_branch) is None:
            run.superseded_at = now
            return True
        try:
            with db.begin_nested(), open_repository(github, installation, repo) as remote:
                current = remote.pull(run.pull_number)
                events.schedule_current(db, settings, github, installation, repo, current)
        except events.RetryDelivery:
            return True
        except ApiError as error:
            if error.status_code == 404:
                run.superseded_at = now
            else:
                logger.info("github_active_scan_deferred run_id=%s code=%s", run.id, error.code)
        return True


def publish_no_sql_once(database: Database, settings: Settings, github: GitHubClient) -> bool:
    """Recover or create a successful check for a verified no-change generation."""
    with database.session() as db:
        now = _begin(db)
        run = db.scalar(
            select(GitHubPRRun)
            .where(
                GitHubPRRun.outcome == "no_sql", GitHubPRRun.superseded_at.is_(None),
                GitHubPRRun.check_run_id.is_(None),
                or_(GitHubPRRun.check_retry_at.is_(None), GitHubPRRun.check_retry_at <= now),
            ).order_by(GitHubPRRun.created_at, GitHubPRRun.id).limit(1)
        )
        if run is None:
            return False
        installation, repo = run.installation_id, run.repository_id
        events.lock_pr(db, installation, repo, run.pull_number)
        db.refresh(run, with_for_update=True)
        if run.superseded_at is not None or run.check_run_id is not None:
            return True
        scope = events.approved_scope(db, settings, installation, repo, run.base_branch)
        if scope is None:
            run.superseded_at = now
            return True
        binding, environment = scope
        try:
            with open_repository(github, installation, repo, checks="write") as remote:
                pull = remote.pull(run.pull_number)
                revision = pull.revision(installation, repo)
                if (
                    pull.state != "open" or events.input_key(binding, revision) != run.input_key
                ):
                    run.superseded_at = now
                    return True
                resolved = resolve_pr_inputs(
                    github, binding, environment, revision, max_sql_bytes=settings.max_sql_bytes,
                )
                if resolved.status != "no_sql":
                    run.check_retry_at = now + RETRY_DELAY
                    return True
                run.check_run_id = remote.no_sql_check(run.id, revision.head_sha)
                run.check_retry_at = None
        except ApiError as error:
            run.check_retry_at = now + RETRY_DELAY
            logger.info("github_no_sql_check_deferred run_id=%s code=%s", run.id, error.code)
        return True


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    if (settings.database_url is None or settings.github_app_id is None
            or settings.github_private_key_file is None):
        logger.error("GitHub reconciliation requires database access, App ID, and private key file")
        return 1
    stop = Event()
    for signum in (SIGINT, SIGTERM):
        signal(signum, lambda *_args: stop.set())
    database = Database(postgres_url(settings.database_url), settings.dependency_timeout_seconds)
    next_scan = 0.0
    try:
        with httpx.Client(
            verify=ssl.create_default_context(), trust_env=False,
            timeout=settings.dependency_timeout_seconds,
        ) as http:
            github = GitHubClient(http, settings.github_app_id, settings.github_private_key_file)
            while not stop.is_set():
                try:
                    consume_once(database, settings, github)
                    publish_no_sql_once(database, settings, github)
                    if monotonic() >= next_scan:
                        reconcile_once(database, settings, github)
                        reconcile_active_once(database, settings, github)
                        next_scan = monotonic() + SCAN_INTERVAL.total_seconds()
                except (DBAPIError, events.RetryDelivery) as error:
                    logger.warning("github_cycle_deferred error_type=%s", type(error).__name__)
                stop.wait(1)
    finally:
        database.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
