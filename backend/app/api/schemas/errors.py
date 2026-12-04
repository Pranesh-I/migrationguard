from typing import Annotated

from pydantic import Field, StringConstraints

from app.api.schemas.common import Output

RequestID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]


class FieldError(Output):
    location: list[str | int] = Field(description="Request location followed by the field path")
    code: str = Field(description="Machine-readable validation rule that failed")


class ErrorResponse(Output):
    code: str
    message: str
    request_id: RequestID
    field_errors: list[FieldError] | None = None
