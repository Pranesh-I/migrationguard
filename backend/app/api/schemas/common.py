from datetime import UTC, datetime
from typing import Annotated, Generic, TypeVar
from uuid import UUID

from fastapi import Depends, Query
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)

from app.domain.policy import Role

SLUG_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
EMAIL_PATTERN = r"^[a-z0-9.!#$%&'*+/=?^_{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$"
Slug = Annotated[str, StringConstraints(max_length=63, pattern=SLUG_PATTERN)]

# FastAPI decodes JSON before validating it. Let these fields parse wire strings.
BodyUUID = Annotated[UUID, Field(strict=False)]
BodyRole = Annotated[Role, Field(strict=False)]


def _normalize_email(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


Email = Annotated[
    str, StringConstraints(max_length=320, pattern=EMAIL_PATTERN),
    BeforeValidator(_normalize_email),
]


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcTimestamp = Annotated[AwareDatetime, AfterValidator(_utc)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Output(BaseModel):
    model_config = ConfigDict(strict=True, from_attributes=True)


Item = TypeVar("Item", bound=Output)


class Page(Output, Generic[Item]):
    items: list[Item]
    next_cursor: str | None


class Pagination:
    def __init__(
        self,
        limit: Annotated[int, Query(ge=1, le=100, description="Maximum items per page")] = 50,
        cursor: Annotated[
            str | None,
            Query(min_length=1, max_length=96, description="Previous page's next_cursor"),
        ] = None,
    ) -> None:
        self.limit = limit
        self.cursor = cursor


Paging = Annotated[Pagination, Depends()]
