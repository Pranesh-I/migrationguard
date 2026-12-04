from typing import Literal

from app.api.schemas.common import Output


class LivenessResponse(Output):
    status: Literal["ok"]


class DependencyChecks(Output):
    postgresql: bool
    redis: bool


class ReadinessResponse(Output):
    status: Literal["ready", "unavailable"]
    checks: DependencyChecks
