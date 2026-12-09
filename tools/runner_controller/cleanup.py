"""Find and remove expired MigrationGuard guests on the dedicated runner daemon."""

import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from time import monotonic, sleep, time_ns

KIND_LABEL = "com.migrationguard.kind"
SANDBOX_LABEL = "com.migrationguard.sandbox-run"
LEASE_LABEL = "com.migrationguard.lease"
EXPIRY_LABEL = "com.migrationguard.expires-unix-ms"
NAME_PREFIX = "mg-rehearsal-"
SWEEP_TIMEOUT = 20
COMMAND_TIMEOUT = 5
_LEGACY_TTL_MS = 65_000
_ID = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(rf"/{NAME_PREFIX}[0-9a-f]{{32}}")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_EPOCH = re.compile(r"[0-9]{1,15}")


class CleanupError(Exception):
    """The runner could not confirm its guest inventory or cleanup."""


@dataclass(frozen=True, slots=True)
class SweepResult:
    removed: int
    active: int


def run_command(
    args: list[str], *, timeout: float, data: bytes | None = None,
) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if key != "RUNNER_TOKEN"}
    return subprocess.run(
        args, input=data, capture_output=True, env=env, timeout=timeout, check=False,
    )


def _gone(result: subprocess.CompletedProcess) -> bool:
    return any(text in result.stderr for text in (b"No such container:", b"No such object:"))


def _command(args: list[str], deadline: float) -> subprocess.CompletedProcess:
    remaining = min(COMMAND_TIMEOUT, deadline - monotonic())
    if remaining <= 0:
        raise CleanupError("Guest cleanup deadline elapsed")
    try:
        return run_command(args, timeout=remaining)
    except (OSError, subprocess.TimeoutExpired):
        raise CleanupError("Docker cleanup command did not complete") from None


def remove_guest(reference: str, *, deadline: float | None = None) -> None:
    """Wait for removal, including when Docker's auto-remove or the sweeper raced us."""
    if deadline is None:
        deadline = monotonic() + COMMAND_TIMEOUT
    while True:
        result = _command(["docker", "rm", "--force", reference], deadline)
        if result.returncode == 0 or _gone(result):
            return
        stderr = result.stderr
        removing = b"removal of container" in stderr and b"already in progress" in stderr
        if not removing:
            raise CleanupError("Guest removal could not be confirmed")
        sleep(0.1)


def _owned_expiry(container: dict, identifier: str) -> int | None:
    labels = container["Config"].get("Labels") or {}
    if (
        container["Id"] != identifier or not _NAME.fullmatch(container["Name"])
        or labels.get(KIND_LABEL) != "rehearsal"
        or not _UUID.fullmatch(labels.get(SANDBOX_LABEL, ""))
        or not _UUID.fullmatch(labels.get(LEASE_LABEL, ""))
    ):
        return None
    if EXPIRY_LABEL in labels:
        expires = labels[EXPIRY_LABEL]
        if not _EPOCH.fullmatch(expires):
            raise CleanupError("Invalid rehearsal guest expiration label")
        return int(expires)
    # Guests from the first controller release had ownership labels but no deadline label.
    created_at = datetime.fromisoformat(container["Created"])
    if created_at.utcoffset() is None:
        raise ValueError("Missing creation timezone")
    return int(created_at.timestamp() * 1000) + _LEGACY_TTL_MS


def sweep_expired() -> SweepResult:
    """Only remove positively identified expired guests, using immutable Docker IDs."""
    deadline = monotonic() + SWEEP_TIMEOUT
    inventory = _command(
        ["docker", "ps", "--all", "--quiet", "--no-trunc", "--filter",
         f"label={KIND_LABEL}=rehearsal"],
        deadline,
    )
    if inventory.returncode:
        raise CleanupError("Guest inventory is unavailable")
    removed = active = 0
    for line in inventory.stdout.splitlines():
        try:
            identifier = line.decode("ascii")
            if not _ID.fullmatch(identifier):
                raise ValueError("Invalid Docker ID")
            details = _command(["docker", "container", "inspect", identifier], deadline)
            if details.returncode:
                if _gone(details):
                    continue
                raise CleanupError("Guest inspection failed")
            [container] = json.loads(details.stdout)
            expiry = _owned_expiry(container, identifier)
        except (KeyError, TypeError, ValueError):
            raise CleanupError("Invalid guest inventory metadata") from None
        if expiry is None:
            continue
        if expiry > time_ns() // 1_000_000:
            active += 1
        else:
            remove_guest(identifier, deadline=deadline)
            removed += 1
    return SweepResult(removed=removed, active=active)


def main() -> int:
    try:
        result = sweep_expired()
    except CleanupError:
        print("Rehearsal guest sweep could not complete")
        return 1
    print(f"Removed {result.removed} expired rehearsal guest(s), {result.active} active")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
