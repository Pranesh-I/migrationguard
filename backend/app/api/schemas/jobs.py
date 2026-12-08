"""Job status and result response models."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from app.analysis.rules import Finding, Severity
from app.analysis.verdict import RehearsalStatus, Verdict
from app.api.schemas.common import Output, UtcTimestamp


class JobStatus(Output):
    job_id: UUID = Field(validation_alias="id")
    environment_id: UUID
    state: Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED"]
    phase: str | None
    attempt: int
    rerun_generation: int
    created_at: UtcTimestamp
    updated_at: UtcTimestamp
    finished_at: UtcTimestamp | None
    error_code: str | None
    report_id: UUID | None = None


class ReportSummary(Output):
    # Clients branch on this. See docs/report-contract.md for the versioning rules.
    report_format: Literal["report-v1"] = "report-v1"
    report_id: UUID = Field(validation_alias="id")
    job_id: UUID
    created_at: UtcTimestamp
    max_severity: Severity = Field(strict=False)
    coverage: Literal["OBSERVED", "UNKNOWN"]
    coverage_reasons: list[str]
    rehearsal: RehearsalStatus = Field(strict=False)
    verdict: Verdict = Field(strict=False)
    verdict_reasons: list[str]


class ReportDetail(ReportSummary):
    findings: list[Finding]
