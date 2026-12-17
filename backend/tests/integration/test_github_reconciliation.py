import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.models import (
    AnalysisEvidenceSnapshot,
    AnalysisJob,
    AnalysisReport,
    ApprovedFixtureRecipe,
    Environment,
    GitHubBinding,
    GitHubCheckOutbox,
    GitHubDeliveryOutbox,
    GitHubPRRun,
    Migration,
    OutboxEvent,
)
from app.db.session import Database
from app.integrations.github import bindings, checks, events, intake, reconciler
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


def test_concurrent_commits_retry_and_only_publish_current_head(scheduling, monkeypatch):
    database, settings, github, remote, env_id = scheduling
    send(database, remote)
    drain(database, settings, github)
    initial, = runs(database, env_id)
    entered = Event()
    release = Event()
    resolve = events.resolve_pr_inputs

    def interrupted_resolve(client, binding, env, revision, **kwargs):
        if revision.head_sha == "e" * 40:
            entered.set()
            assert release.wait(timeout=10)
            return PRSQLInputs(
                revision, binding.baseline_snapshot_id, "review", reason="pr_revision_changed",
            )
        return resolve(client, binding, env, revision, **kwargs)

    monkeypatch.setattr(events, "resolve_pr_inputs", interrupted_resolve)
    remote.head = "e" * 40
    stale = send(database, remote)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(reconciler.consume_once, database, settings, github)
        try:
            assert entered.wait(timeout=10)
            remote.head = "f" * 40
            latest = send(database, remote)
            assert pool.submit(
                reconciler.consume_once, database, settings, github,
            ).result(timeout=10)
        finally:
            release.set()
        assert first.result(timeout=10)

    with database.session() as db:
        for delivery_id in (stale, latest):
            entry = db.get(GitHubDeliveryOutbox, delivery_id)
            assert entry.processed_at is None and entry.retry_after > datetime.now(UTC)
            entry.retry_after = datetime.now(UTC) - timedelta(seconds=1)
    drain(database, settings, github)
    superseded, current = runs(database, env_id)
    assert superseded.id == initial.id and superseded.superseded_at is not None
    assert current.head_sha == "f" * 40 and current.generation == 2
    assert checks.publish_once(database, settings, github)
    assert checks.publish_once(database, settings, github)
    assert not checks.publish_once(database, settings, github)
    assert remote.publications == [(current.id, "f" * 40)]
    with database.session() as db:
        assert db.get(GitHubPRRun, current.id).check_run_id == 2001
        assert db.get(GitHubPRRun, initial.id).check_run_id is None
        for delivery_id in (stale, latest):
            entry = db.get(GitHubDeliveryOutbox, delivery_id)
            assert entry.processed_at is not None and entry.retry_after is None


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
    assert previous.head_sha == current.head_sha == "f" * 40
    assert current.request_id == request_id and current.generation == 2
    assert checks.publish_once(database, settings, github)
    assert remote.publications[-1] == (current.id, remote.head)
    assert not checks.publish_once(database, settings, github)
    with database.session() as db:
        assert db.get(GitHubPRRun, previous.id).check_run_id == 2001
        assert db.get(GitHubPRRun, current.id).check_run_id == 2002


def test_github_read_failure_retries_delivery_without_duplicate_run(scheduling, monkeypatch):
    database, settings, github, remote, env_id = scheduling
    remote.head = "f" * 40
    delivery = send(database, remote)

    def unavailable(_number):
        raise ApiError(503, "github_unavailable", "GitHub is unavailable")

    with monkeypatch.context() as failure:
        failure.setattr(remote, "pull", unavailable)
        assert reconciler.consume_once(database, settings, github)
        assert not reconciler.consume_once(database, settings, github)
    assert runs(database, env_id) == []
    with database.session() as db:
        entry = db.get(GitHubDeliveryOutbox, delivery)
        assert entry.processed_at is None and entry.retry_after > datetime.now(UTC)
        entry.retry_after = datetime.now(UTC) - timedelta(seconds=1)

    drain(database, settings, github)
    send(database, remote)
    drain(database, settings, github)
    current, = runs(database, env_id)
    assert current.head_sha == "f" * 40 and current.generation == 1
    assert checks.publish_once(database, settings, github)
    assert not checks.publish_once(database, settings, github)
    assert remote.publications == [(current.id, remote.head)]
    with database.session() as db:
        assert db.get(GitHubPRRun, current.id).check_run_id == 2001
        entry = db.get(GitHubDeliveryOutbox, delivery)
        assert entry.processed_at is not None and entry.retry_after is None


def test_baseline_change_fences_old_check_until_binding_is_reapproved(scheduling, client):
    database, settings, github, remote, env_id = scheduling
    remote.head = "f" * 40
    send(database, remote)
    drain(database, settings, github)
    original, = runs(database, env_id)

    environment = f"/api/v1/environments/{env_id}"
    refreshed = post(client, environment + "/snapshots", manifest(columns=[{
        "name": "email", "position": 1, "type": "text", "nullable": True,
        "default": None, "identity": None, "generated": None,
    }]), 201).json()["id"]
    post(client, environment + "/baseline", {"snapshot_id": refreshed}, 200)
    assert checks.publish_once(database, settings, github)
    send(database, remote)
    drain(database, settings, github)
    stale, = runs(database, env_id)
    assert stale.superseded_at is not None and stale.check_run_id is None
    assert not remote.publications

    with database.session() as db:
        actor = db.get(GitHubBinding, env_id).approved_by
        _, approved_environment = bindings.for_admin(db, env_id, actor, write=True)
        bindings.save(db, approved_environment, actor, bindings.BindingInput(
            installation_id=INSTALL, repository_id=REPO, base_branch="main",
            sql_directory="migrations", baseline_snapshot_id=UUID(refreshed),
        ))
    send(database, remote)
    drain(database, settings, github)
    stale, current = runs(database, env_id)
    assert stale.baseline_snapshot_id == original.baseline_snapshot_id
    assert current.baseline_snapshot_id == UUID(refreshed)
    assert current.input_key != stale.input_key and current.head_sha == stale.head_sha
    assert current.generation == 2 and current.superseded_at is None
    assert checks.publish_once(database, settings, github)
    assert not checks.publish_once(database, settings, github)
    assert remote.publications == [(current.id, "f" * 40)]
    with database.session() as db:
        assert db.get(GitHubPRRun, current.id).check_run_id == 2001


@pytest.mark.parametrize("close_webhook", [True, False], ids=["webhook", "poll"])
def test_closed_pr_retires_unpublished_check(scheduling, close_webhook):
    database, settings, github, remote, env_id = scheduling
    remote.head = "f" * 40
    send(database, remote)
    drain(database, settings, github)
    initial, = runs(database, env_id)

    remote.state = "closed"
    if close_webhook:
        send(database, remote, action="closed")
        drain(database, settings, github)
    else:
        with database.session() as db:
            db.get(GitHubPRRun, initial.id).reconciled_at -= reconciler.SCAN_INTERVAL
        assert reconciler.reconcile_active_once(database, settings, github)

    send(database, remote, action="synchronize")
    drain(database, settings, github)
    retired, = runs(database, env_id)
    assert retired.superseded_at is not None and retired.check_run_id is None
    assert checks.publish_once(database, settings, github)
    assert not checks.publish_once(database, settings, github)
    assert remote.publications == []
    with database.session() as db:
        assert db.get(GitHubCheckOutbox, initial.id).processed_at is not None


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
    assert posts[-1]["conclusion"] == "action_required"
    with database.session() as db:
        assert db.get(GitHubPRRun, old.id).check_run_id is None
        assert db.get(GitHubPRRun, current.id).check_run_id == 500
        report = db.scalar(select(AnalysisReport).where(AnalysisReport.job_id == current.job_id))
        route = f"/api/v1/reports/{report.id}"
        dashboard_url = f"{str(settings.app_origin).rstrip('/')}/reports/{report.id}"
        assert posts[-1]["details_url"] == dashboard_url
        assert set(posts[-1]["output"]) == {"title", "summary"}
        assert "ALTER TABLE" not in json.dumps(posts[-1])
    assert client.get(route).status_code == 200
    client.cookies.clear()
    assert client.get(route).status_code == 401


def test_github_freezes_only_environment_approved_fixture(scheduling, platform_database, tenants):
    database, settings, github, remote, env_id = scheduling
    owner_db = Database(platform_database.migration, 10)
    foreign_id = UUID(tenants[1].inventory.environment_id)
    try:
        with owner_db.session() as db:
            foreign = db.get(Environment, foreign_id)
            db.add(ApprovedFixtureRecipe(
                org_id=foreign.org_id, project_id=foreign.project_id,
                environment_id=foreign.id, recipe_key="shopsphere-v1",
            ))
        send(database, remote)
        drain(database, settings, github)
        first = runs(database, env_id)[0]
        with database.session() as db:
            job = db.get(AnalysisJob, first.job_id)
            assert db.get(AnalysisEvidenceSnapshot, job.evidence_snapshot_id).fixture_sha256 is None
        with owner_db.session() as db:
            env = db.get(Environment, env_id)
            recipe = ApprovedFixtureRecipe(
                org_id=env.org_id, project_id=env.project_id,
                environment_id=env.id, recipe_key="shopsphere-v1",
            )
            db.add(recipe)
            db.flush()
            recipe_id = recipe.id
        send(database, remote)
        drain(database, settings, github)
        previous, current = runs(database, env_id)
        assert previous.superseded_at is not None and current.input_key != previous.input_key
        with database.session() as db:
            job = db.get(AnalysisJob, current.job_id)
            frozen = db.get(AnalysisEvidenceSnapshot, job.evidence_snapshot_id)
            assert frozen.evidence["fixture_revision"] == {
                "recipe_id": str(recipe_id), "recipe_key": "shopsphere-v1",
            }
            assert db.get(Migration, frozen.migration_id).recipe_id == recipe_id
        send(database, remote)
        drain(database, settings, github)
        assert len(runs(database, env_id)) == 2
    finally:
        owner_db.close()
