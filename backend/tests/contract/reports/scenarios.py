"""Build the frozen report-v1 fixtures from the real analyzer, worker and API models.

Regenerate after an intentional, compatible contract change:

    docker compose run --rm --build -v ./backend:/src -w /src tests \
        python -m tests.contract.reports.scenarios --write

Every SQL input below carries PRIVATE markers in literals and comments. The contract
tests prove none of them reach a report or a shareable excerpt.
"""

import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from app.analysis.report_contract import REPORT_FORMAT, failure_excerpt, shareable_excerpt
from app.analysis.verdict import RehearsalStatus
from app.api.reports import report_detail
from app.api.schemas.dependencies import (
    CoverageSummary,
    DependencyExplorer,
    ObservedDependency,
    VersionCoverage,
)
from app.api.schemas.jobs import JobStatus
from app.jobs.pipeline import (
    FixtureRevision,
    FrozenInputs,
    SourceFile,
    evaluate_static,
    parse_inputs,
)
from app.jobs.report import report_fields

FIXTURES = Path(__file__).with_name("v1")
PRIVATE_MARKERS = (
    "PRIVATE", "alice@private.example", "sk_live_", "4111-1111", "s3cr3t",
)
CUTOFF = datetime(2026, 12, 7, 12, tzinfo=UTC)
ENVIRONMENT = UUID("6f1c2a10-0000-4000-8000-000000000001")
SNAPSHOT = UUID("6f1c2a10-0000-4000-8000-000000000002")
SNAPSHOT_SHA = "5" * 64
USER = UUID("6f1c2a10-0000-4000-8000-0000000000a1")
ORDER = UUID("6f1c2a10-0000-4000-8000-0000000000a2")
PAYMENT = UUID("6f1c2a10-0000-4000-8000-0000000000a3")
SERVICES = ((USER, "user-v1"), (ORDER, "order-v1"), (PAYMENT, "payment-v1"))


@dataclass(frozen=True)
class Scenario:
    key: str
    number: int
    description: str
    files: tuple[tuple[str, str], ...]
    evidence: tuple[tuple[UUID, str, str | None, dict], ...] = ()
    stale: tuple[UUID, ...] = ()
    rehearsal: RehearsalStatus | None = RehearsalStatus.PASSED
    failure: str | None = None


def _baseline() -> dict:
    columns = [
        {"name": "id", "position": 1, "type": "bigint", "nullable": False, "default": None},
        {"name": "email", "position": 2, "type": "text", "nullable": True, "default": None},
    ]
    return {
        "schemas": [{"name": "public", "tables": [
            {"name": "users", "columns": columns, "indexes": [], "constraints": []},
        ]}],
        "unsupported_features": [],
    }


def _observed(service: UUID, version: str, column: str | None, changes: dict):
    return ObservedDependency.model_validate({
        "service_id": service, "version": version, "schema_name": "public",
        "table_name": "users", "column_name": column, "operation": "SELECT",
        "kind": "relation" if column is None else "column", "snapshot_sha256": SNAPSHOT_SHA,
        "first_observed_at": CUTOFF - timedelta(hours=6),
        "last_observed_at": CUTOFF - timedelta(minutes=5), "count": 42,
        "status": "current", "reason": None,
    } | changes)


def _evidence(scenario: Scenario) -> DependencyExplorer:
    versions = [
        VersionCoverage(
            service_id=service, version=version, active_since=CUTOFF - timedelta(days=3),
            status="UNKNOWN" if service in scenario.stale else "OBSERVED",
            reasons=["stale_heartbeat"] if service in scenario.stale else [],
            last_heartbeat_at=CUTOFF - (
                timedelta(hours=2) if service in scenario.stale else timedelta(minutes=1)
            ),
            seen=42, unresolved=0, dropped=0,
        )
        for service, version in SERVICES
    ]
    unknown = bool(scenario.stale)
    return DependencyExplorer(
        evidence_as_of=CUTOFF, window_started_at=CUTOFF - timedelta(days=30),
        baseline_snapshot_id=SNAPSHOT, baseline_sha256=SNAPSHOT_SHA,
        coverage=CoverageSummary(
            status="UNKNOWN" if unknown else "OBSERVED",
            reasons=["stale_heartbeat"] if unknown else [], versions=versions,
        ),
        items=[_observed(*item) for item in scenario.evidence], next_cursor=None,
    )


class _Runner:
    def __init__(self, status: RehearsalStatus | None) -> None:
        self.status = status

    def rehearse(self, inputs: FrozenInputs) -> RehearsalStatus | None:
        return self.status


def _ids(number: int) -> tuple[UUID, UUID]:
    return (
        UUID(f"6f1c2a10-0000-4000-8000-0000000{number:02d}b01"),
        UUID(f"6f1c2a10-0000-4000-8000-0000000{number:02d}c01"),
    )


def _job(job_id: UUID, *, state: str, report_id: UUID | None, error: str | None) -> dict:
    row = SimpleNamespace(
        id=job_id, environment_id=ENVIRONMENT, state=state,
        phase="parse" if state == "FAILED" else "report_ready", attempt=4 if error else 1,
        rerun_generation=0, created_at=CUTOFF, updated_at=CUTOFF + timedelta(seconds=9),
        finished_at=CUTOFF + timedelta(seconds=9), error_code=error,
    )
    status = JobStatus.model_validate(row).model_copy(update={"report_id": report_id})
    return status.model_dump(mode="json", by_alias=True)


def build(scenario: Scenario) -> dict:
    job_id, report_id = _ids(scenario.number)
    document = {
        "report_format": REPORT_FORMAT,
        "scenario": scenario.key,
        "description": scenario.description,
        "migration_files": [{"path": path, "sql": sql} for path, sql in scenario.files],
    }
    if scenario.failure is not None:
        job = _job(job_id, state="FAILED", report_id=None, error=scenario.failure)
        return document | {"job": job, "report": None, "excerpt": failure_excerpt(job)}

    files = tuple(
        SourceFile(number, path, sql, sha256(sql.encode()).hexdigest())
        for number, (path, sql) in enumerate(scenario.files, 1)
    )
    inputs = FrozenInputs(
        files, _baseline(), _evidence(scenario), True,
        FixtureRevision(UUID(int=7), "shopsphere-v1", "7" * 64),
    )
    result = evaluate_static(inputs, parse_inputs(inputs), _Runner(scenario.rehearsal))
    fields, findings = report_fields(result)
    row = SimpleNamespace(id=report_id, job_id=job_id, created_at=CUTOFF, **fields)
    report = report_detail(row, findings).model_dump(mode="json", by_alias=True)
    job = _job(job_id, state="COMPLETED", report_id=report_id, error=None)
    return document | {"job": job, "report": report, "excerpt": shareable_excerpt(report)}


SCENARIOS = (
    Scenario(
        "destructive", 1,
        "Golden ShopSphere case: dropping users.email blocks. User and Order read the column; "
        "Payment reads only users.id and is not affected.",
        (("0001_drop_email.sql",
          "-- PRIVATE ticket: alice@private.example asked to remove her address\n"
          "ALTER TABLE public.users DROP COLUMN email;\n"),),
        evidence=(
            (USER, "user-v1", "email", {}), (ORDER, "order-v1", "email", {}),
            (PAYMENT, "payment-v1", "id", {}),
        ),
    ),
    Scenario(
        "additive", 2,
        "Low-risk control: a nullable column with no default on a table read by explicit "
        "columns, full coverage and a passed rehearsal gives PASS.",
        (("0002_add_referral.sql",
          "/* PRIVATE rollout key s3cr3t */\n"
          "ALTER TABLE public.users ADD COLUMN referral_code text;\n"),),
        evidence=((USER, "user-v1", "email", {}), (PAYMENT, "payment-v1", "id", {})),
    ),
    Scenario(
        "uncertainty", 3,
        "Unknown control: the same low-risk change reviews because the active Order "
        "version stopped sending heartbeats, so its absence of reads proves nothing.",
        (("0003_add_referral.sql",
          "-- PRIVATE card 4111-1111-1111-1111 must never appear in reports\n"
          "ALTER TABLE public.users ADD COLUMN referral_code text;\n"),),
        evidence=((USER, "user-v1", "email", {}),),
        stale=(ORDER,),
    ),
    Scenario(
        "unsupported", 4,
        "Unsupported change: a defaulted column, a data UPDATE and a function body. The "
        "analyzer stops modeling after the first unsupported statement and asks for review.",
        (("0004_backfill_plan.sql",
          "ALTER TABLE public.users ADD COLUMN plan text DEFAULT 'PRIVATE-default-plan';\n"
          "UPDATE public.users SET email = 'alice@private.example' WHERE id = 1;\n"
          "CREATE FUNCTION public.mask_email(value text) RETURNS text LANGUAGE sql\n"
          "AS $$ SELECT 'sk_live_PRIVATE' || value $$;\n"),),
        evidence=((USER, "user-v1", "email", {}),),
    ),
    Scenario(
        "platform_failure", 5,
        "Platform failure: the worker exhausted its four attempts, so there is no report. "
        "The GitHub check fails with a retry message.",
        (("0005_add_referral.sql",
          "-- PRIVATE note s3cr3t\nALTER TABLE public.users ADD COLUMN referral_code text;\n"),),
        failure="attempts_exhausted",
    ),
)


def render(document: dict) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    if argv != ["--write"]:
        print("Usage: python -m tests.contract.reports.scenarios --write", file=sys.stderr)
        return 2
    FIXTURES.mkdir(exist_ok=True)
    for scenario in SCENARIOS:
        path = FIXTURES / f"{scenario.number:02d}_{scenario.key}.json"
        path.write_text(render(build(scenario)), encoding="utf-8", newline="\n")
        print(path.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
