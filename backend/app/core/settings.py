from pathlib import Path
from typing import Self
from uuid import UUID

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


def postgres_url(value: SecretStr) -> URL:
    try:
        url = make_url(value.get_secret_value())
    except (ArgumentError, ValueError):
        raise ValueError("Expected a PostgreSQL connection URL") from None
    if url.drivername != "postgresql+psycopg" or not (url.host and url.database and url.username):
        raise ValueError("Use a postgresql+psycopg URL with a host, database, and user")
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    database_url: SecretStr | None = None
    migration_database_url: SecretStr | None = None
    celery_broker_url: SecretStr | None = None
    app_origin: AnyHttpUrl = AnyHttpUrl("http://localhost:8080")
    dependency_timeout_seconds: int = Field(default=2, ge=1, le=10)
    session_ttl_seconds: int = Field(default=28800, ge=60, le=604800)
    auth_rate_limit: int = Field(default=20, ge=1, le=1000)
    auth_rate_window_seconds: int = Field(default=60, ge=1, le=3600)
    invitation_ttl_seconds: int = Field(default=604800, ge=3600, le=2592000)
    audit_retention_days: int = Field(default=180, ge=1, le=3650)
    audit_retention_batch_size: int = Field(default=1000, ge=1, le=10000)
    max_sql_bytes: int = Field(default=262144, ge=1, le=262144)
    analysis_intake_paused: bool = False
    telemetry_rate_limit: int = Field(default=120, ge=1, le=1000)
    telemetry_rate_window_seconds: int = Field(default=60, ge=1, le=3600)
    runner_image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    github_app_id: int | None = Field(default=None, gt=0)
    github_private_key_file: Path | None = None
    github_webhook_secret: SecretStr | None = None
    github_installation_organizations: dict[int, UUID] = Field(default_factory=dict)

    @field_validator("github_app_id", mode="before")
    @classmethod
    def optional_github_app_id(cls, value):
        return None if value == "" else value

    @field_validator("app_origin")
    @classmethod
    def validate_origin(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        extra_parts = (value.username, value.password, value.query, value.fragment)
        if value.path not in (None, "", "/") or any(part is not None for part in extra_parts):
            raise ValueError("APP_ORIGIN must contain only the scheme, host, and optional port")
        return value

    @field_validator("database_url", "migration_database_url")
    @classmethod
    def validate_postgres(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            postgres_url(value)
        return value

    @field_validator("celery_broker_url")
    @classmethod
    def validate_broker(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().startswith(("redis://", "rediss://")):
            raise ValueError("Use a redis or rediss connection URL")
        return value

    @model_validator(mode="after")
    def validate_database_roles(self) -> Self:
        if self.database_url and self.migration_database_url:
            runtime = postgres_url(self.database_url)
            migration = postgres_url(self.migration_database_url)
            if runtime.username == migration.username:
                raise ValueError("Use distinct database users for runtime and migrations")
        return self
