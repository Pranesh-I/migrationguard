import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import (
    AnalysisJob,
    AnalysisReport,
    Environment,
    GitHubBinding,
    GitHubCheckOutbox,
    GitHubPRRun,
    Migration,
    OutboxEvent,
)
from app.db.session import Database
from app.integrations.github import checks, events, intake, reconciler
from app.integrations.github.client import GitHubClient, InstallationToken
from app.integrations.github.pr_inputs import PRSQLFile, PRSQLInputs
from app.integrations.github.repository import CHECK_NAME, Check, Pull, Repository
from app.jobs.worker import process_job
from tests.integration.browser import use_session
from tests.integration.test_snapshots import manifest, post, scope

pytestmark = pytest.mark.integration
INSTALL, REPO, APP = 31065, 37065, 5065
BASE = "b" * 40


class Remote:
    head = "a" * 40
    base = BASE
    state = "open"
    permitted = False
    requested = None
    publications = None

    def pull(self, number):
        return Pull.model_validate({
            "number": number, "state": self.state,
            "head": {"ref": "branch", "sha": self.head, "repo": {"id": REPO}},
            "base": {"ref": "main", "sha": self.base, "repo": {"id": REPO}},
        })

    def open_pulls(self, branch, page):
        assert (branch, page) == ("main", 1)
        return [self.pull(1)]

    def publish_check(self, run_id, head, output):
        assert output["conclusion"] == "success"
        self.publications.append((run_id, head))
        return len(self.publications) + 2000

    def check(self, check_id):
        return self.requested

    def may_rerequest(self, login):
        assert login == "demo-maintainer"
        return self.permitted


@pytest.fixture
def scheduling(client, tenants, engine, platform_database, monkeypatch):
    home, _ = tenants
    use_session(client, home.admin["token"])
    baseline = post(client, scope(home) + "/snapshots", manifest(), 201).json()["id"]
    post(client, scope(home) + "/baseline", {"snapshot_id": baseline}, 200)
    env_id = UUID(home.inventory.environment_id)
    with Session(engine) as db, db.begin():
        env = db.get(Environment, env_id)
        settings = client.app.state.settings
        settings.github_installation_organizations = {INSTALL: env.org_id}
        db.add(GitHubBinding(
            org_id=env.org_id, project_id=env.project_id, environment_id=env.id,
            installation_id=INSTALL, repository_id=REPO, base_branch="main",
            sql_directory="migrations", baseline_snapshot_id=UUID(baseline),
            approved_by=UUID(home.admin["id"]),
        ))
    remote = Remote()
    remote.publications = []
    github = SimpleNamespace(app_id=APP)

    @contextmanager
    def open_remote(_github, installation, repo, **_):
        assert (installation, repo) == (INSTALL, REPO)
        yield remote

    def resolve(_github, binding, _env, revision, **_):
        if revision.head_sha == "f" * 40:
            return PRSQLInputs(revision, binding.baseline_snapshot_id, "no_sql")
        column = "nickname" if revision.head_sha == "a" * 40 else "preferred_name"
        return PRSQLInputs(
            revision, binding.baseline_snapshot_id, "ready",
            files=(PRSQLFile("migrations/001-add.sql",
                             f"ALTER TABLE public.users ADD COLUMN {column} text;",
                             "c" * 40, "d" * 64),),
        )

    monkeypatch.setattr(reconciler, "open_repository", open_remote)
    monkeypatch.setattr(checks, "open_repository", open_remote)
    monkeypatch.setattr(events, "resolve_pr_inputs", resolve)
    monkeypatch.setattr(checks, "resolve_pr_inputs", resolve)
    database = Database(platform_database.runtime, 10)
    try:
        yield database, settings, github, remote, env_id
    finally:
        database.close()
        with Session(engine) as db, db.begin():
            db.execute(delete(GitHubPRRun).where(GitHubPRRun.environment_id == env_id))
            db.execute(delete(GitHubBinding).where(GitHubBinding.environment_id == env_id))


def send(database, remote, *, check=False, action="synchronize", head=None):
    identifier = uuid4()
    context = {
        "base_ref": "main", "base_sha": remote.base, "head_sha": head or remote.head,
        "pull_request_number": 1,
    }
    kind = "check_run" if check else "pull_request"
    if check:
        context = {"check_run_id": remote.requested.id, "head_sha": remote.head,
                   "sender_login": "demo-maintainer"}
    with database.session() as db:
        intake.record(db, identifier, identifier.hex * 2,
                      intake.Delivery(INSTALL, REPO, kind, action, context))
    return identifier


def drain(database, settings, github):
    for _ in range(30):
        if not reconciler.consume_once(database, settings, github):
            return
    pytest.fail("GitHub work did not drain")


def runs(database, env_id):
    with database.session() as db:
        return list(db.scalars(select(GitHubPRRun).where(
            GitHubPRRun.environment_id == env_id,
        ).order_by(GitHubPRRun.generation)))


def test_rapid_heads_dedupe_and_lost_delivery_are_recovered(scheduling):
    database, settings, github, remote, env_id = scheduling
    send(database, remote)
    drain(database, settings, github)
    send(database, remote)
    drain(database, settings, github)
    assert len(runs(database, env_id)) == 1

    remote.head = "e" * 40
    send(database, remote)
    drain(database, settings, github)
    remote.head = "d" * 40
    assert reconciler.reconcile_once(database, settings, github)

    # A late delivery must not move the active generation backwards.
    send(database, remote, head="e" * 40)
    drain(database, settings, github)
    observed = runs(database, env_id)
    assert [run.head_sha for run in observed] == ["a" * 40, "e" * 40, "d" * 40]
    assert [run.generation for run in observed] == [1, 2, 3]
    assert all(run.superseded_at for run in observed[:2])
    assert observed[-1].superseded_at is None
    assert len({run.job_id for run in observed}) == 3
    with database.session() as db:
        assert all(db.get(AnalysisJob, run.job_id).environment_id == env_id for run in observed)
        assert db.scalar(select(func.count()).select_from(Migration).where(
            Migration.environment_id == env_id, Migration.source == "github",
        )) == 3
        assert db.scalar(select(func.count()).select_from(OutboxEvent).where(
            OutboxEvent.job_id.in_([run.job_id for run in observed]),
        )) == 3


def test_no_sql_check_and_authorized_current_rerequest(scheduling):
    database, settings, github, remote, env_id = scheduling
    remote.head = "f" * 40
    send(database, remote)
    drain(database, settings, github)
    assert checks.publish_once(database, settings, github)
    initial, = runs(database, env_id)
    assert initial.job_id is None and initial.outcome == "no_sql"
    assert remote.publications == [(initial.id, remote.head)]
    remote.requested = Check.model_validate({
        "id": initial.check_run_id, "head_sha": remote.head, "name": CHECK_NAME,
        "app": {"id": APP}, "external_id": str(initial.id),
    })
    send(database, remote, check=True, action="rerequested")
    drain(database, settings, github)
    assert len(runs(database, env_id)) == 1

    remote.permitted = True
    request_id = send(database, remote, check=True, action="rerequested")
    drain(database, settings, github)
    send(database, remote, check=True, action="rerequested")
    drain(database, settings, github)
    previous, current = runs(database, env_id)
    assert previous.superseded_at is not None
    assert current.request_id == request_id and current.generation == 2
    assert checks.publish_once(database, settings, github)
    assert remote.publications[-1] == (current.id, remote.head)
    assert not checks.publish_once(database, settings, github)


def allow_retry(database, run_id):
    with database.session() as db:
        entry = db.get(GitHubCheckOutbox, run_id)
        assert entry.processed_at is None and entry.retry_after > datetime.now(UTC)
        entry.retry_after = datetime.now(UTC) - timedelta(seconds=1)


def test_check_outbox_recovers_5xx_and_fences_stale_base(scheduling, client, monkeypatch):
    database, settings, github, remote, env_id = scheduling
    send(database, remote)
    drain(database, settings, github)
    old, = runs(database, env_id)
    assert not checks.publish_once(database, settings, github)
    assert process_job(database, old.job_id)

    posts = []
    accepted = []

    def transport(request):
        if request.method == "GET":
            assert request.url.path.endswith(f"/commits/{remote.head}/check-runs")
            return httpx.Response(200, json={"total_count": len(accepted), "check_runs": accepted})
        assert request.method == "POST" and request.url.path.endswith("/check-runs")
        payload = json.loads(request.content)
        posts.append(payload)
        if payload["external_id"] != str(old.id):
            accepted.append({
                "id": 500, "app": {"id": APP},
                **{key: payload[key] for key in ("name", "head_sha", "external_id")},
            })
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(transport)) as http:
        token = InstallationToken(token="fixture", expires_at=datetime.now(UTC) + timedelta(1))
        repository = Repository(GitHubClient(http, APP, Path("unused")), token, "owner/demo")

        @contextmanager
        def open_remote(_github, installation, repo, *, checks):
            assert (installation, repo, checks) == (INSTALL, REPO, "write")
            yield SimpleNamespace(pull=remote.pull, publish_check=repository.publish_check)

        monkeypatch.setattr(checks, "open_repository", open_remote)
        assert checks.publish_once(database, settings, github)
        assert not checks.publish_once(database, settings, github)
        allow_retry(database, old.id)

        # GitHub changed the base but the webhook has not yet reached MigrationGuard.
        # The old generation must not publish, even though it targets the same head SHA.
        remote.base = "9" * 40
        assert checks.publish_once(database, settings, github)
        assert len(posts) == 1 and not accepted
        send(database, remote)
        drain(database, settings, github)
        previous, current = runs(database, env_id)
        assert previous.superseded_at is not None and current.head_sha == previous.head_sha
        assert process_job(database, current.job_id)
        assert checks.publish_once(database, settings, github)
        assert not checks.publish_once(database, settings, github)
        allow_retry(database, current.id)
        assert checks.publish_once(database, settings, github)
        assert not checks.publish_once(database, settings, github)

    assert len(posts) == 2 and len(accepted) == 1
    assert accepted[0]["external_id"] == str(current.id)
    with database.session() as db:
        assert db.get(GitHubPRRun, old.id).check_run_id is None
        assert db.get(GitHubPRRun, current.id).check_run_id == 500
        report = db.scalar(select(AnalysisReport).where(AnalysisReport.job_id == current.job_id))
        route = f"/api/v1/reports/{report.id}"
        assert posts[-1]["details_url"] == str(settings.app_origin).rstrip("/") + route
        assert set(posts[-1]["output"]) == {"title", "summary"}
        assert "ALTER TABLE" not in json.dumps(posts[-1])
    assert client.get(route).status_code == 200
    client.cookies.clear()
    assert client.get(route).status_code == 401
