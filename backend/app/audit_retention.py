"""Preview or remove one bounded batch of expired audit events."""

import sys
from argparse import ArgumentParser
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import SQLAlchemyError

from app.core.settings import Settings, postgres_url
from app.db.session import Database
from app.domain import audit


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Delete the selected expired events")
    args = parser.parse_args(argv)
    database = None
    try:
        settings = Settings()
        if settings.migration_database_url is None:
            print("MIGRATION_DATABASE_URL is required for audit retention", file=sys.stderr)
            return 1
        database = Database(postgres_url(settings.migration_database_url),
                            settings.dependency_timeout_seconds)
        cutoff = datetime.now(UTC) - timedelta(days=settings.audit_retention_days)
        limit = settings.audit_retention_batch_size
        with database.session() as db:
            count = (audit.prune(db, cutoff, limit) if args.apply
                     else len(db.scalars(audit.retention_candidates(cutoff, limit)).all()))
    except (SQLAlchemyError, ValueError):
        print("Audit retention could not be completed", file=sys.stderr)
        return 1
    finally:
        if database is not None:
            database.close()
    operation = "deleted" if args.apply else "eligible_in_batch"
    print(f"audit_retention {operation}={count} cutoff={cutoff.isoformat()} batch_limit={limit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
