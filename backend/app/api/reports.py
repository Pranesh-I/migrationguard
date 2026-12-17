"""Read published reports and their finding provenance."""

import json
from collections.abc import Iterable
from uuid import UUID

from fastapi import APIRouter
from pydantic import TypeAdapter
from sqlalchemy import select

from app.analysis.rules import Finding
from app.api.deps import DB, CurrentUser
from app.api.errors import error_responses
from app.api.schemas.common import Page, Paging
from app.api.schemas.jobs import ReportDetail, ReportSummary
from app.core.errors import ApiError
from app.db.models import AnalysisFinding, AnalysisJob, AnalysisReport
from app.domain import inventory
from app.jobs import history

router = APIRouter(tags=["reports"], responses=error_responses(401, 403, 404, 422))
_FINDING = TypeAdapter(Finding)


@router.get("/environments/{environment_id}/reports")
def list_reports(
    environment_id: UUID,
    user: CurrentUser,
    db: DB,
    paging: Paging,
) -> Page[ReportSummary]:
    _, environment = inventory.get_environment_scope(db, environment_id, user.id)
    query = select(AnalysisReport).join(AnalysisJob).where(*history.environment_jobs(environment))
    rows, cursor = inventory.page(db, query, AnalysisReport, paging.limit, paging.cursor)
    return Page[ReportSummary](
        items=[ReportSummary.model_validate(row) for row in rows],
        next_cursor=cursor,
    )


@router.get("/reports/{report_id}")
def get_report(report_id: UUID, user: CurrentUser, db: DB) -> ReportDetail:
    row = db.scalar(
        select(AnalysisReport).where(
            AnalysisReport.id == report_id,
            AnalysisReport.job_id.in_(
                history.visible_jobs(user.id).with_only_columns(AnalysisJob.id),
            ),
        )
    )
    if row is None:
        raise ApiError(404, "not_found", "Report not found")
    history.get_job(db, row.job_id, user.id)
    if row.details_expired_at is not None:
        raise ApiError(
            410, "report_details_expired", "Report details expired; its summary remains in history"
        )
    findings = db.scalars(
        select(AnalysisFinding.details)
        .where(
            AnalysisFinding.report_id == row.id,
        )
        .order_by(AnalysisFinding.position)
    )
    return report_detail(row, findings)


def report_detail(row: object, findings: Iterable[dict]) -> ReportDetail:
    """Build the public report from a stored report row and its ordered finding documents."""
    return ReportDetail.model_validate(
        ReportSummary.model_validate(row).model_dump(by_alias=False)
        | {"id": row.id, "findings": [_FINDING.validate_json(json.dumps(f)) for f in findings]},
    )
