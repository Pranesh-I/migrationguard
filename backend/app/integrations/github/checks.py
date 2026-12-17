"""Publish terminal PR results from the durable GitHub check outbox."""

import logging
from datetime import timedelta

from sqlalchemy import func, or_, select, text

from app.core.errors import ApiError
from app.core.settings import Settings
from app.db.models import AnalysisJob, AnalysisReport, GitHubCheckOutbox, GitHubPRRun
from app.db.session import Database
from app.integrations.github import events
from app.integrations.github.client import GitHubClient
from app.integrations.github.pr_inputs import resolve_pr_inputs
from app.integrations.github.repository import open_repository

logger = logging.getLogger(__name__)
RETRY_DELAY = timedelta(seconds=30)
_VERDICTS = {
    "PASS": ("success", "Compatibility checks passed."),
    "REVIEW": ("action_required", "Review the analysis findings before merging."),
    "BLOCK": ("failure", "The analysis identified a condition that blocks merging."),
}


def _output(run: GitHubPRRun, job: AnalysisJob | None, report: AnalysisReport | None,
            origin: str) -> dict:
    details_url = None
    if run.outcome == "no_sql":
        conclusion, title = "success", "No in-scope SQL changes"
        summary = "The verified pull request changes no configured SQL files."
    elif run.outcome == "review":
        conclusion, title = "action_required", "SQL inputs require review"
        summary = "MigrationGuard could not verify all SQL inputs for this pull request."
    elif job.state == "COMPLETED" and report is not None:
        conclusion, summary = _VERDICTS[report.verdict]
        title = f"Compatibility verdict: {report.verdict}"
        details_url = f"{origin.rstrip('/')}/reports/{report.id}"
    else:
        conclusion, title = "failure", "Compatibility analysis unavailable"
        summary = "MigrationGuard did not produce a report. Request a new analysis to try again."
    body = {"conclusion": conclusion, "output": {"title": title, "summary": summary}}
    if details_url is not None:
        body["details_url"] = details_url
    return body


def publish_once(database: Database, settings: Settings, github: GitHubClient) -> bool:
    """Process one ready publication and commit its receipt or retry time."""
    with database.session() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        now = db.scalar(select(func.clock_timestamp()))
        candidate = db.execute(
            select(GitHubCheckOutbox, GitHubPRRun, AnalysisJob, AnalysisReport)
            .join(GitHubPRRun, GitHubPRRun.id == GitHubCheckOutbox.run_id)
            .outerjoin(AnalysisJob, AnalysisJob.id == GitHubPRRun.job_id)
            .outerjoin(AnalysisReport, AnalysisReport.job_id == AnalysisJob.id)
            .where(
                GitHubCheckOutbox.processed_at.is_(None),
                or_(
                    GitHubPRRun.superseded_at.is_not(None),
                    GitHubPRRun.check_run_id.is_not(None),
                    GitHubCheckOutbox.retry_after.is_(None),
                    GitHubCheckOutbox.retry_after <= now,
                ),
                or_(
                    GitHubPRRun.superseded_at.is_not(None),
                    GitHubPRRun.check_run_id.is_not(None),
                    GitHubPRRun.outcome != "scheduled",
                    AnalysisJob.state.in_(("COMPLETED", "FAILED")),
                ),
            ).order_by(GitHubCheckOutbox.created_at, GitHubCheckOutbox.run_id).limit(1)
            .with_for_update(of=GitHubCheckOutbox, skip_locked=True)
        ).one_or_none()
        if candidate is None:
            return False
        outbox, run, job, report = candidate
        installation, repo = run.installation_id, run.repository_id
        try:
            events.lock_pr(db, installation, repo, run.pull_number)
        except events.RetryDelivery:
            return False
        db.refresh(run, with_for_update=True)
        if run.superseded_at is None and run.check_run_id is None:
            scope = events.approved_scope(db, settings, installation, repo, run.base_branch,
                                          lock=True)
            if scope is None:
                run.superseded_at = now
            else:
                binding, environment = scope
                try:
                    with open_repository(github, installation, repo, checks="write") as remote:
                        pull = remote.pull(run.pull_number)
                        revision = pull.revision(installation, repo)
                        if (
                            pull.state != "open" or pull.base.repo is None
                            or pull.base.repo.id != repo
                            or events.input_key(
                                binding, revision, events.approved_recipe(db, binding),
                            ) != run.input_key
                        ):
                            run.superseded_at = now
                        else:
                            if run.outcome == "no_sql":
                                resolved = resolve_pr_inputs(
                                    github, binding, environment, revision,
                                    max_sql_bytes=settings.max_sql_bytes,
                                )
                                if resolved.status != "no_sql":
                                    raise events.RetryDelivery
                            run.check_run_id = remote.publish_check(
                                run.id, run.head_sha,
                                _output(run, job, report, str(settings.app_origin)),
                            )
                except (ApiError, events.RetryDelivery) as error:
                    outbox.retry_after = now + RETRY_DELAY
                    logger.info("github_check_deferred run_id=%s error_type=%s",
                                run.id, type(error).__name__)
                    return True
        outbox.processed_at = now
        outbox.retry_after = None
        return True
