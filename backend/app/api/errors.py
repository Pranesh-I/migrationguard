from fastapi import Request
from fastapi.responses import JSONResponse

from app.core.errors import ApiError


def error_response(request: Request, status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"code": code, "message": message, "request_id": request.state.request_id},
        status_code=status_code,
    )


async def api_error_response(request: Request, error: ApiError) -> JSONResponse:
    response = error_response(request, error.status_code, error.code, error.message)
    response.headers["Cache-Control"] = "no-store"
    if error.retry_after is not None:
        response.headers["Retry-After"] = str(error.retry_after)
    return response
