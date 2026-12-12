from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import (
    AnalysisJob,
    Environment,
    GitHubBinding,
    GitHubPRRun,
    Migration,
    OutboxEvent,
)
from app.db.session import Database
from app.integrations.github import events, intake, reconciler
from app.integrations.github.pr_inputs import PRSQLFile, PRSQLInputs
from app.integrations.github.repository import CHECK_NAME, Check, Pull
from tests.integration.browser import use_session
from tests.integration.test_snapshots import manifest, post, scope

pytestmark = pytest.mark.integration
INSTALL, REPO, APP = 31065, 37065, 5065
BASE = "b" * 40


class Remote:
    head = "a" * 40
    state = "open"
    permitted = False
    requested = None
    publications = None

    def pull(self, number):
        return Pull.model_validate({
            "number": number, "state": self.state,
            "head": {"ref": "branch", "sha": self.head, "repo": {"id": REPO}},
            "base": {"ref": "main", "sha": BASE, "repo": {"id": REPO}},
        })

    def open_pulls(self, branch, page):
        assert (branch, page) == ("main", 1)
        return [self.pull(1)]

    def no_sql_check(self, run_id, head):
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
    monkeypatch.setattr(events, "resolve_pr_inputs", resolve)
    monkeypatch.setattr(reconciler, "resolve_pr_inputs", resolve)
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
        "base_ref": "main", "base_sha": BASE, "head_sha": head or remote.head,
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
    assert reconciler.publish_no_sql_once(database, settings, github)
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
    assert reconciler.publish_no_sql_once(database, settings, github)
    assert remote.publications[-1] == (current.id, remote.head)
    assert not reconciler.publish_no_sql_once(database, settings, github)
