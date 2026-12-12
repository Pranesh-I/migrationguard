from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.core.errors import ApiError
from app.integrations.github.client import GitHubClient, InstallationToken
from app.integrations.github.repository import CHECK_NAME, Repository

pytestmark = pytest.mark.unit


def test_create_timeout_recovers_the_same_check_by_external_id():
    run = uuid4()
    head = "a" * 40
    recorded = []
    check = {"id": 12, "name": CHECK_NAME, "external_id": str(run),
             "head_sha": head, "app": {"id": 7}}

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
            repository.no_sql_check(run, head)
        assert failed.value.status_code == 503
        assert repository.no_sql_check(run, head) == 12
        assert recorded == [check]
