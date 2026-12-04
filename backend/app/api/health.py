from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError

router = APIRouter(tags=["health"])


@router.get("/healthz")
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
def readiness(request: Request) -> JSONResponse:
    database = request.app.state.database
    broker = request.app.state.broker
    try:
        broker_ready = broker is not None and bool(broker.ping())
    except RedisError:
        broker_ready = False
    database_ready = database is not None and database.ready()
    is_ready = database_ready and broker_ready
    return JSONResponse(
        {
            "status": "ready" if is_ready else "unavailable",
            "checks": {"postgresql": database_ready, "redis": broker_ready},
        },
        status_code=status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
    )
