from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.api.schemas.errors import ErrorResponse, FieldError
from app.core.errors import ApiError

_DESCRIPTIONS = {
    401: "Authentication required or credentials invalid",
    403: "Role or browser protection check failed",
    404: "Resource not found in the caller's scope",
    409: "Resource or state conflict",
    413: "Request body is too large",
    415: "Unsupported request content type",
    422: (
        "`invalid_request` for invalid paths, fields or query parameters, "
        "`invalid_cursor` for a malformed pagination cursor, or "
        "`password_required` when accepting an invitation requires a new password."
    ),
    429: "Too many requests",
    500: "Internal server error",
    503: "Service temporarily unavailable",
}

def error_responses(*statuses: int) -> dict:
    """Describe the same error shape the handlers actually send."""
    responses = {
        status: {
            "model": ErrorResponse,
            "description": _DESCRIPTIONS[status],
            "headers": {"X-Request-ID": {"schema": {"type": "string"}}},
        }
        for status in statuses
    }
    if 429 in responses:
        responses[429]["headers"]["Retry-After"] = {
            "description": "Seconds to wait before retrying",
            "schema": {"type": "integer", "minimum": 1},
        }
    return responses


def error_response(
    request: Request, status_code: int, code: str, message: str,
    *, field_errors: list[FieldError] | None = None,
) -> JSONResponse:
    body = ErrorResponse(
        code=code, message=message, request_id=request.state.request_id, field_errors=field_errors,
    )
    return JSONResponse(
        body.model_dump(exclude_none=True), status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


async def api_error_response(request: Request, error: ApiError) -> JSONResponse:
    response = error_response(request, error.status_code, error.code, error.message)
    if error.retry_after is not None:
        response.headers["Retry-After"] = str(error.retry_after)
    return response


async def http_error(request: Request, error: HTTPException) -> JSONResponse:
    response = error_response(
        request, error.status_code, "http_error", "The request could not be completed"
    )
    if error.headers:
        response.headers.update(error.headers)
    return response


async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    fields = []
    for issue in error.errors()[:20]:
        code = issue["type"]
        location = issue["loc"]
        # Unknown keys come from callers. Omit the key itself, along with inputs,
        # raw messages, and contexts that could contain a password or token.
        if code == "extra_forbidden":
            location = location[:-1]
        fields.append(FieldError(location=list(location), code=code))
    return error_response(
        request, 422, "invalid_request", "The request failed validation", field_errors=fields,
    )
