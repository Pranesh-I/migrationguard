"""Bounded owner-only retention, with previews and project locks protecting active work."""

import argparse
import json
from datetime import timedelta

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.settings import Settings, postgres_url
from app.db.models import Project
from app.db.session import Database

POLICY = {
    "observation_buckets": ("day", 30),
    "coverage_buckets": ("day", 30),
    "telemetry_batches": ("created_at", 7),
    "audit_events": ("created_at", 180),
}
ACTIVE = """
 SELECT EXISTS (SELECT 1 FROM analysis_jobs WHERE project_id=:project
                AND state IN ('QUEUED','RUNNING'))
 OR EXISTS (SELECT 1 FROM outbox_events o JOIN analysis_jobs j ON j.id=o.job_id
            WHERE j.project_id=:project AND o.sent_at IS NULL)
 OR EXISTS (SELECT 1 FROM github_check_outbox o JOIN github_pr_runs r ON r.id=o.run_id
            WHERE r.project_id=:project AND o.processed_at IS NULL)
"""


def retain(db, *, apply=False, batch=100, now=None):
    if not 1 <= batch <= 1000:
        raise ValueError("Retention batch must be between 1 and 1000")
    db.execute(text("SET LOCAL statement_timeout='15s'"))
    db.execute(text("SET LOCAL lock_timeout='2s'"))
    if apply:
        db.execute(text("SET LOCAL migrationguard.retention='on'"))
    now = now or db.scalar(text("SELECT statement_timestamp()"))
    counts = {}
    for table, (column, days) in POLICY.items():
        # Only fixed identifiers above are interpolated. All values are bound parameters.
        selection = (
            f"SELECT ctid FROM {table} WHERE {column}<:cutoff ORDER BY {column} LIMIT :batch"
        )
        cutoff = now - timedelta(days=days)
        parameters = {"cutoff": cutoff.date() if column == "day" else cutoff, "batch": batch}
        if apply:
            sql = (
                f"WITH expired AS ({selection} FOR UPDATE SKIP LOCKED) DELETE FROM {table} "
                "WHERE ctid IN (SELECT ctid FROM expired) RETURNING 1"
            )
        else:
            sql = selection
        counts[table] = len(db.execute(text(sql), parameters).all())
    # Select only projects with expired retained objects; idle projects cannot starve later ones.
    candidates = db.scalars(
        select(Project)
        .where(
            text("""
      EXISTS (SELECT 1 FROM migrations m WHERE m.project_id=projects.id
              AND m.created_at<:inputs_cutoff AND m.inputs_expired_at IS NULL)
      OR EXISTS (SELECT 1 FROM analysis_evidence_snapshots e WHERE e.project_id=projects.id
                 AND e.created_at<:inputs_cutoff AND e.inputs_expired_at IS NULL)
      OR EXISTS (SELECT 1 FROM analysis_reports r JOIN analysis_jobs j ON j.id=r.job_id
                 WHERE j.project_id=projects.id AND r.created_at<:report_cutoff
                 AND r.details_expired_at IS NULL)
    """)
        )
        .where(text("NOT (" + ACTIVE.replace(":project", "projects.id") + ")"))
        .order_by(Project.id)
        .limit(batch)
        .with_for_update(skip_locked=True),
        {"inputs_cutoff": now - timedelta(days=90), "report_cutoff": now - timedelta(days=180)},
    ).all()
    counts.update(migrations=0, frozen_inputs=0, report_details=0, active_projects_skipped=0)
    remaining = batch
    for project in candidates:
        if db.scalar(text(ACTIVE), {"project": project.id}):
            counts["active_projects_skipped"] += 1
            continue
        params = {
            "project": project.id,
            "cutoff": now - timedelta(days=90),
            "batch": remaining,
            "now": now,
        }
        for table, key, column, days in (
            ("migrations", "migrations", "inputs_expired_at", 90),
            ("analysis_evidence_snapshots", "frozen_inputs", "inputs_expired_at", 90),
            ("analysis_reports", "report_details", "details_expired_at", 180),
        ):
            params.update(cutoff=now - timedelta(days=days), batch=remaining)
            scope = (
                "project_id=:project"
                if table != "analysis_reports"
                else "job_id IN (SELECT id FROM analysis_jobs WHERE project_id=:project)"
            )
            ids = list(
                db.scalars(
                    text(
                        f"SELECT id FROM {table} WHERE {scope} AND created_at<:cutoff "
                        f"AND {column} IS NULL ORDER BY created_at,id "
                        "LIMIT :batch FOR UPDATE SKIP LOCKED"
                    ),
                    params,
                )
            )
            counts[key] += len(ids)
            remaining -= len(ids)
            if apply:
                for identifier in ids:
                    if table == "migrations":
                        db.execute(
                            text("UPDATE migrations SET inputs_expired_at=:now WHERE id=:id"),
                            {"now": now, "id": identifier},
                        )
                        db.execute(
                            text(
                                "UPDATE migration_files SET sql_text='' "
                                "WHERE migration_id=:id AND sql_text<>''"
                            ),
                            {"id": identifier},
                        )
                    elif table == "analysis_evidence_snapshots":
                        db.execute(
                            text(
                                "UPDATE analysis_evidence_snapshots SET evidence='{}', "
                                "inputs_expired_at=:now WHERE id=:id"
                            ),
                            {"now": now, "id": identifier},
                        )
                    else:
                        db.execute(
                            text(
                                "UPDATE analysis_jobs SET static_result=NULL WHERE id IN "
                                "(SELECT job_id FROM analysis_reports WHERE id=:id)"
                            ),
                            {"id": identifier},
                        )
                        db.execute(
                            text("DELETE FROM analysis_findings WHERE report_id=:id"),
                            {"id": identifier},
                        )
                        db.execute(
                            text(
                                "UPDATE analysis_reports SET details_expired_at=:now WHERE id=:id"
                            ),
                            {"now": now, "id": identifier},
                        )
    return {
        "operation": "applied" if apply else "preview",
        "batch_per_bucket": batch,
        "input_or_report_batch": batch,
        "counts": counts,
        "at": now.isoformat(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--batch", type=int, default=100)
    args = parser.parse_args()
    database = None
    try:
        settings = Settings()
        if settings.migration_database_url is None:
            raise ValueError("Owner migration connection required")
        database = Database(postgres_url(settings.migration_database_url), 10)
        with database.session() as db:
            result = retain(db, apply=args.apply, batch=args.batch)
        print(json.dumps(result))
        return 0
    except (ValueError, SQLAlchemyError):
        print(json.dumps({"status": "failed", "operation": "retention"}))
        return 1
    finally:
        if database is not None:
            database.close()


if __name__ == "__main__":
    raise SystemExit(main())
