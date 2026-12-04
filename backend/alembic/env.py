from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema

from app.core.settings import Settings, postgres_url
from app.db import models  # noqa: F401 - register the ORM tables for Alembic
from app.db.base import Base

VERSION_SCHEMA = "migration_meta"


def database_url():
    override = context.config.attributes.get("database_url")
    if override is not None:
        return override
    value = Settings().migration_database_url
    if value is None:
        raise RuntimeError("MIGRATION_DATABASE_URL is required")
    return postgres_url(value)


def run_migrations() -> None:
    if context.is_offline_mode():
        context.configure(
            dialect_name="postgresql",
            target_metadata=Base.metadata,
            version_table_schema=VERSION_SCHEMA,
            literal_binds=True,
        )
        with context.begin_transaction():
            context.execute(CreateSchema(VERSION_SCHEMA, if_not_exists=True))
            context.run_migrations()
        return

    engine = create_engine(database_url(), hide_parameters=True, poolclass=NullPool)
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(VERSION_SCHEMA, if_not_exists=True))
            context.configure(
                connection=connection,
                target_metadata=Base.metadata,
                version_table_schema=VERSION_SCHEMA,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
