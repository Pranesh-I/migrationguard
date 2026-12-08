from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

import pytest

from app.analysis.verdict import RehearsalStatus, Verdict
from app.api.schemas.dependencies import CoverageSummary, DependencyExplorer
from app.jobs.pipeline import (
    FixtureRevision,
    FrozenInputs,
    SourceFile,
    evaluate_static,
    parse_inputs,
)

pytestmark = pytest.mark.unit


def test_injected_runner_can_resolve_rehearsal_without_orm_objects():
    sql = "CREATE TABLE public.example (id int);"
    evidence = DependencyExplorer(
        evidence_as_of=datetime(2026, 12, 7, 12, tzinfo=UTC),
        window_started_at=datetime(2026, 12, 7, tzinfo=UTC),
        baseline_snapshot_id=None, baseline_sha256=None,
        coverage=CoverageSummary(status="OBSERVED", reasons=[], versions=[]),
        items=[], next_cursor=None,
    )
    inputs = FrozenInputs(
        (SourceFile(1, "create.sql", sql, sha256(sql.encode()).hexdigest()),),
        {"schemas": [{"name": "public", "tables": []}], "unsupported_features": []},
        evidence, True, FixtureRevision(UUID(int=1), "demo-v1", "a" * 64),
    )
    projection = parse_inputs(inputs)

    class Runner:
        def rehearse(self, frozen: FrozenInputs) -> RehearsalStatus:
            assert frozen is inputs
            return RehearsalStatus.PASSED

    pending = evaluate_static(inputs, projection)
    assert pending.rehearsal_required and pending.decision.verdict == Verdict.REVIEW
    complete = evaluate_static(inputs, projection, Runner())
    assert not complete.rehearsal_required and complete.decision.verdict == Verdict.PASS
