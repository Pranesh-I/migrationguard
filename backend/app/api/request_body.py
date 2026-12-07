from fastapi import Request

from app.core.errors import ApiError


async def bounded_json(
    request: Request, *, limit: int, expected: str, too_large: str, limit_message: str,
) -> bytes:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(415, "unsupported_media_type", expected)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise ApiError(413, too_large, limit_message)
        body.extend(chunk)
    return bytes(body)
