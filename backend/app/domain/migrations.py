"""Validate and retain exact SQL upload inputs for later analysis."""

import re
from hashlib import sha256
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.models import ApprovedFixtureRecipe, Environment, Membership, Migration, MigrationFile
from app.domain import audit
from app.domain.policy import Permission, allows

_PATH_PART = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*")


def sql_path_bytes(path: str) -> bytes:
    parts = path.split("/")
    plain = all(_PATH_PART.fullmatch(part) and not part.endswith(".") for part in parts)
    if not plain or not path.lower().endswith(".sql") or len(path) > 255:
        raise ApiError(422, "invalid_sql_path", "Use a plain relative .sql path")
    return path.encode("ascii")


def prepare_files(
    files: list[tuple[str, str]], max_sql_bytes: int,
) -> tuple[str, list[MigrationFile]]:
    bundle = sha256()
    paths = set()
    rows = []
    total_bytes = 0
    for sequence, (path, sql_text) in enumerate(files, 1):
        path_bytes = sql_path_bytes(path)
        key = path.lower()
        if key in paths:
            raise ApiError(422, "duplicate_sql_path", "Each SQL file path must be unique")
        paths.add(key)
        try:
            content = sql_text.encode("utf-8")
        except UnicodeError:
            raise ApiError(422, "invalid_sql_file", "SQL files must contain valid UTF-8") from None
        if "\0" in sql_text or not sql_text.strip():
            raise ApiError(422, "invalid_sql_file", "SQL files must be nonempty text without NULs")
        total_bytes += len(content)
        if total_bytes > max_sql_bytes:
            raise ApiError(413, "migration_too_large", "SQL files exceed the bundle byte limit")
        # Length framing distinguishes boundaries while retaining the supplied order and bytes.
        for part in (path_bytes, content):
            bundle.update(len(part).to_bytes(4, "big"))
            bundle.update(part)
        rows.append(MigrationFile(sequence=sequence, path=path, sql_text=sql_text,
                                  sha256=sha256(content).hexdigest()))
    return bundle.hexdigest(), rows


def store_bundle(
    db: Session, environment: Environment, user_id: UUID, *, source: str,
    recipe_id: UUID | None, files: list[tuple[str, str]], max_sql_bytes: int,
) -> Migration:
    digest, rows = prepare_files(files, max_sql_bytes)
    if recipe_id is not None:
        recipe = db.scalar(select(ApprovedFixtureRecipe.id).where(
            ApprovedFixtureRecipe.id == recipe_id,
            ApprovedFixtureRecipe.org_id == environment.org_id,
            ApprovedFixtureRecipe.project_id == environment.project_id,
            ApprovedFixtureRecipe.environment_id == environment.id,
        ).with_for_update(read=True, key_share=True))
        if recipe is None:
            raise ApiError(404, "not_found", "Approved fixture recipe not found")
    migration = Migration(
        org_id=environment.org_id, project_id=environment.project_id,
        environment_id=environment.id, submitted_by=user_id, source=source,
        recipe_id=recipe_id, sha256=digest, file_count=len(rows),
    )
    db.add(migration)
    db.flush()
    for row in rows:
        row.migration_id = migration.id
    db.add_all(rows)
    audit.record(db, action=audit.Action.MIGRATION_UPLOADED, target=audit.Target.MIGRATION,
                 target_id=migration.id, org_id=migration.org_id, actor_id=user_id)
    return migration


def for_environment(environment: Environment) -> Select[tuple[Migration]]:
    return select(Migration).where(
        Migration.org_id == environment.org_id, Migration.project_id == environment.project_id,
        Migration.environment_id == environment.id,
    )


def get_bundle(db: Session, migration_id: UUID, user_id: UUID) -> Migration:
    row = db.execute(
        select(Migration, Membership.role)
        .join(Membership, Membership.org_id == Migration.org_id)
        .where(Migration.id == migration_id, Membership.user_id == user_id)
    ).first()
    if row is None:
        raise ApiError(404, "not_found", "Migration not found")
    migration, role = row
    if not allows(role, Permission.ANALYZE):
        raise ApiError(403, "forbidden", "Your role does not allow reading uploaded SQL")
    return migration


def list_files(db: Session, migration: Migration) -> list[MigrationFile]:
    return list(db.scalars(select(MigrationFile).where(
        MigrationFile.migration_id == migration.id,
    ).order_by(MigrationFile.sequence)))
