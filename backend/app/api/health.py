from fastapi import APIRouter, Request, Response, status
from redis.exceptions import RedisError

from app.api.schemas.health import DependencyChecks, LivenessResponse, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get("/healthz")
def liveness() -> LivenessResponse:
    return LivenessResponse(status="ok")


@router.get("/readyz", responses={503: {"model": ReadinessResponse}})
def readiness(request: Request, response: Response) -> ReadinessResponse:
    database = request.app.state.database
    broker = request.app.state.broker
    try:
        broker_ready = broker is not None and bool(broker.ping())
    except RedisError:
        broker_ready = False
    database_ready = database is not None and database.ready()
    is_ready = database_ready and broker_ready
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status="ready" if is_ready else "unavailable",
        checks=DependencyChecks(postgresql=database_ready, redis=broker_ready),
    )
