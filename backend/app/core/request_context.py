from contextvars import ContextVar
from uuid import UUID

# Copied into the request's worker thread by the ASGI stack.
request_id: ContextVar[UUID | None] = ContextVar("request_id", default=None)
