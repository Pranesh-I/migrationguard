from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.core.errors import ApiError
from app.integrations.github.checks import _output
from app.integrations.github.client import GitHubClient, InstallationToken
from app.integrations.github.repository import CHECK_NAME, Repository

pytestmark = pytest.mark.unit


def test_create_timeout_recovers_the_same_check_by_external_id():
    run = uuid4()
    head = "a" * 40
    recorded = []
    check = {"id": 12, "name": CHECK_NAME, "external_id": str(run),
             "head_sha": head, "app": {"id": 7}}
    output = _output(SimpleNamespace(outcome="no_sql"), None, None, "https://demo.example")

    def request(req):
        if req.method == "GET":
            assert req.url.path == f"/repos/owner/demo/commits/{head}/check-runs"
            return httpx.Response(200, json={
                "total_count": len(recorded), "check_runs": recorded,
            })
        assert req.method == "POST" and req.url.path == "/repos/owner/demo/check-runs"
        assert str(run).encode() in req.content
        assert b'"conclusion":"success"' in req.content
        recorded.append(check)
        raise httpx.ReadTimeout("The provider stored the check and the response was lost")

    with httpx.Client(transport=httpx.MockTransport(request)) as http:
        token = InstallationToken(
            token="scoped-installation-token", expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
        repository = Repository(GitHubClient(http, 7, Path("unused")), token, "owner/demo")
        with pytest.raises(ApiError) as failed:
            repository.publish_check(run, head, output)
        assert failed.value.status_code == 503
        assert repository.publish_check(run, head, output) == 12
        assert recorded == [check]


@pytest.mark.parametrize(("verdict", "conclusion"), [
    ("PASS", "success"), ("REVIEW", "action_required"), ("BLOCK", "failure"),
])
def test_terminal_verdict_has_only_fixed_summary_and_authenticated_link(verdict, conclusion):
    run = SimpleNamespace(outcome="scheduled")
    job = SimpleNamespace(state="COMPLETED")
    report = SimpleNamespace(id=uuid4(), verdict=verdict, verdict_reasons=["private SQL"])
    output = _output(run, job, report, "https://demo.example/")
    assert output["conclusion"] == conclusion
    assert output["details_url"] == f"https://demo.example/api/v1/reports/{report.id}"
    assert "private SQL" not in str(output)


def test_failure_and_unverified_inputs_cannot_publish_success():
    job = SimpleNamespace(state="FAILED", error_code="private worker error")
    run = SimpleNamespace(outcome="scheduled")
    output = _output(run, job, None, "https://demo.example")
    assert output["conclusion"] == "failure"
    assert "private worker error" not in str(output)
    review = _output(SimpleNamespace(outcome="review"), None, None, "https://demo.example")
    assert review["conclusion"] == "action_required"
    assert "details_url" not in output and "details_url" not in review
