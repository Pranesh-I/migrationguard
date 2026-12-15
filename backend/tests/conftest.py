import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy.engine import URL, make_url


@dataclass(frozen=True)
class TestPlatform:
    runtime: URL
    migration: URL


@contextmanager
def disposable_platform_database(*, revision="head"):
    admin = os.getenv("TEST_DATABASE_ADMIN_URL")
    if not admin:
        pytest.fail("TEST_DATABASE_ADMIN_URL is required for integration tests")

    admin_url = make_url(admin)
    suffix = uuid4().hex
    db_name = f"mg_test_{suffix}"
    runtime_user = f"mg_rt_{suffix}"
    migration_user = f"mg_mig_{suffix}"
    runtime_password, migration_password = token_hex(24), token_hex(24)
    db, runtime, migrator = map(sql.Identifier, (db_name, runtime_user, migration_user))
    server_dsn = admin_url.set(drivername="postgresql").render_as_string(hide_password=False)

    with psycopg.connect(server_dsn, autocommit=True) as connection:
        try:
            connection.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    runtime, sql.Literal(runtime_password)
                )
            )
            connection.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    migrator, sql.Literal(migration_password)
                )
            )
            connection.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(db, migrator))
            connection.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db))
            connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db, runtime))

            users = TestPlatform(
                runtime=admin_url.set(
                    database=db_name, username=runtime_user, password=runtime_password
                ),
                migration=admin_url.set(
                    database=db_name, username=migration_user, password=migration_password
                ),
            )
            config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
            config.attributes["database_url"] = users.migration
            command.upgrade(config, revision)
            migration_dsn = users.migration.set(drivername="postgresql").render_as_string(
                hide_password=False
            )
            with psycopg.connect(migration_dsn) as platform:
                platform.execute(
                    sql.SQL(
                        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}"
                    ).format(runtime)
                )
            yield users
        finally:
            connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(db))
            connection.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(runtime))
            connection.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(migrator))


@pytest.fixture(scope="session")
def platform_database():
    with disposable_platform_database() as platform:
        yield platform
