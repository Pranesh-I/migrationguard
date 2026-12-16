"""Poll the platform over HTTPS and execute eligible synthetic rehearsals."""

import logging
import os
import ssl
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from signal import SIGTERM, signal
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from app.analysis.executable import PROFILE, RECIPES, assess_execution
from app.api.schemas.internal_runner import (
    MAX_LEASE_BYTES,
    RehearsalOutcome,
    ResultSubmission,
    SandboxLease,
    SandboxResult,
)
from pydantic import ValidationError

from infra.deploy.rehearsal_guest import IMAGE_REFERENCE
from tools.runner_controller.audit import (
    AuditError,
    audit_guest,
    controller_slot,
    verify_runner_engine,
)
from tools.runner_controller.cleanup import CleanupError, sweep_expired
from tools.runner_controller.runtime import GuestDeadline, GuestError, run_guest

_ROUTE = "/api/v1/internal/runner/leases"
_ROOT = Path(__file__).resolve().parents[2]
_RESULT_RESERVE = 10
_MAX_LEASE_LIFETIME = timedelta(seconds=75)
logger = logging.getLogger("migrationguard.runner")


class InvalidLease(Exception):
    """The broker returned an unusable lease."""


@dataclass(frozen=True, slots=True)
class Config:
    origin: str
    token: str = field(repr=False)
    environment_id: UUID
    image: str
    ca_file: str | None = None

    @property
    def image_digest(self) -> str:
        return self.image.rsplit("@", 1)[-1]

    @classmethod
    def from_env(cls) -> "Config":
        origin = os.environ["RUNNER_BROKER_ORIGIN"]
        url = urlsplit(origin)
        if (
            url.scheme != "https" or not url.hostname or url.username is not None
            or url.path not in ("", "/") or url.query or url.fragment
        ):
            raise ValueError("Expected an HTTPS broker origin")
        image = os.environ["RUNNER_GUEST_IMAGE"]
        if "@" not in image or not IMAGE_REFERENCE.fullmatch(image):
            raise ValueError("Expected an approved guest registry reference by digest")
        token = os.environ["RUNNER_TOKEN"]
        if not token or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("Expected a runner token")
        ca_file = os.getenv("RUNNER_CA_FILE") or None
        if ca_file is not None and not Path(ca_file).is_absolute():
            raise ValueError("Expected an absolute trusted broker CA file")
        return cls(origin.rstrip("/"), token, UUID(os.environ["RUNNER_ENVIRONMENT_ID"]),
                   image, ca_file)


def broker_client(config: Config) -> httpx.Client:
    verify = ssl.create_default_context(cafile=config.ca_file) if config.ca_file else True
    return httpx.Client(
        base_url=config.origin, trust_env=False, follow_redirects=False, timeout=5.0,
        verify=verify,
        headers={"Authorization": f"Bearer {config.token}", "Accept-Encoding": "identity"},
    )


def poll(client: httpx.Client) -> SandboxLease | None:
    with client.stream("POST", _ROUTE) as response:
        if response.status_code == 204:
            return None
        response.raise_for_status()
        if (response.status_code != 200
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise InvalidLease("Unexpected broker response")
        body = bytearray()
        for chunk in response.iter_raw():
            if len(body) + len(chunk) > MAX_LEASE_BYTES:
                raise InvalidLease("Broker response exceeds its byte limit")
            body.extend(chunk)
    try:
        return SandboxLease.model_validate_json(body)
    except ValidationError:
        raise InvalidLease("Broker response does not match the lease protocol") from None


def _fixture(lease: SandboxLease, config: Config) -> bytes:
    if not 1 <= len(lease.files) <= PROFILE.max_files:
        raise InvalidLease("Invalid migration file count")
    if any(file.sequence != index for index, file in enumerate(lease.files, 1)):
        raise InvalidLease("Migration files are out of order")
    decision = assess_execution(
        lease.files, lease.baseline, profile_name=lease.profile, fixture_key=lease.fixture_key,
        bootstrap_sha256=lease.bootstrap_sha256, baseline_sha256=lease.baseline_sha256,
        image_digest=lease.image_digest, approved_image_digest=config.image_digest,
    )
    if decision.decision != "ELIGIBLE":
        raise InvalidLease("Lease failed execution eligibility")
    recipe = RECIPES[lease.fixture_key]
    with (_ROOT / recipe.bootstrap_path).open("rb") as file:
        contents = file.read(PROFILE.max_bytes + 1)
    if len(contents) > PROFILE.max_bytes or sha256(contents).hexdigest() != recipe.bootstrap_sha256:
        raise InvalidLease("Local fixture failed its checksum")
    return contents


def run_once(client: httpx.Client, config: Config) -> bool:
    lease = poll(client)
    if lease is None:
        return False
    now = datetime.now(UTC)
    if (
        lease.environment_id != config.environment_id
        or not now < lease.expires_at <= now + _MAX_LEASE_LIFETIME
        or not 1 <= lease.attempt < 2**31
    ):
        raise InvalidLease("Unexpected lease scope, attempt, or expiration")
    started = monotonic()
    budget = min(
        PROFILE.wall_timeout_seconds, (lease.expires_at - now).total_seconds() - _RESULT_RESERVE,
    )
    cleanup_unconfirmed = False
    try:
        if budget <= 0:
            raise InvalidLease("Insufficient time to start the guest")
        fixture = _fixture(lease, config)
        outcome = run_guest(lease, config.image, fixture, started + budget)
    except CleanupError:
        outcome = RehearsalOutcome(status="ERROR", error_code="retryable_infrastructure")
        cleanup_unconfirmed = True
    except InvalidLease:
        outcome = RehearsalOutcome(status="ERROR", error_code="invalid_lease")
    except (GuestDeadline, subprocess.TimeoutExpired):
        outcome = RehearsalOutcome(status="ERROR", error_code="wall_timeout")
    except (GuestError, OSError):
        outcome = RehearsalOutcome(status="ERROR", error_code="retryable_infrastructure")
    except (ValueError, KeyError):
        outcome = RehearsalOutcome(status="ERROR", error_code="guest_error")

    result = ResultSubmission(
        job_id=lease.job_id, attempt=lease.attempt, lease_id=lease.lease_id,
        result=SandboxResult(
            **outcome.model_dump(),
            duration_ms=min(
                int((monotonic() - started) * 1000), PROFILE.wall_timeout_seconds * 1000,
            ),
        ),
    )
    try:
        with client.stream(
            "POST", f"{_ROUTE}/{lease.sandbox_run_id}/result",
            content=result.model_dump_json(exclude_none=True),
            headers={"Content-Type": "application/json"},
        ) as response:
            response.raise_for_status()
    finally:
        if cleanup_unconfirmed:
            raise CleanupError("Guest removal could not be confirmed")
    return True


def wait_for_clean_runtime() -> None:
    # A restarted controller must wait for an earlier guest before requesting another lease.
    while sweep_expired().active:
        sleep(2)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        config = Config.from_env()
        with controller_slot():
            verify_runner_engine()
            wait_for_clean_runtime()
            audit_guest(config.image)
            logger.info("Runner startup controls passed")
            with broker_client(config) as client:
                while True:
                    try:
                        worked = run_once(client, config)
                    except (InvalidLease, httpx.HTTPError):
                        logger.warning("Broker poll or result delivery did not complete")
                        sleep(5)
                        continue
                    if not worked:
                        sleep(1)
    except KeyboardInterrupt:
        return 0
    except AuditError as error:
        logger.error("Runner disabled: %s", error)
    except CleanupError:
        logger.error("Guest cleanup could not be confirmed")
    except (KeyError, ValueError):
        logger.error("Invalid runner configuration")
    return 1


def _stop(*_) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal(SIGTERM, _stop)
    raise SystemExit(main())
