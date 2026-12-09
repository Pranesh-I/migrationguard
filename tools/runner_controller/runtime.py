"""Run a single rehearsal in the local container runtime."""

import json
import os
import re
import subprocess
from dataclasses import dataclass
from time import monotonic, sleep
from uuid import uuid4

from app.analysis.operations import Catalog
from app.analysis.parser import project_migration
from app.analysis.schema import canonicalize_manifest
from app.api.schemas.internal_runner import RehearsalOutcome, ResultCode, SandboxLease
from infra.deploy.rehearsal_guest import docker_run_args
from tools.collector.collect import FEATURES, QUERIES, SCOPED, manifest_from_catalog
from tools.runner_controller.outcome import rehearsal_diff

_SETUP = b"""
CREATE ROLE rehearsal LOGIN;
REVOKE TEMPORARY ON DATABASE postgres FROM PUBLIC;
ALTER TABLE public.users OWNER TO rehearsal;
"""


_INVARIANTS = b"""
SELECT json_build_object(
    'row_counts', json_build_array(
        (SELECT count(*) FROM public.users),
        (SELECT count(*) FROM public.orders),
        (SELECT count(*) FROM public.payments)
    ),
    'fixture_integrity',
        NOT EXISTS (
            SELECT 1 FROM public.orders o LEFT JOIN public.users u ON u.id = o.user_id
            WHERE u.id IS NULL
        ) AND NOT EXISTS (
            SELECT 1 FROM public.payments p LEFT JOIN public.orders o ON o.id = p.order_id
            WHERE o.id IS NULL
        )
);
"""
_SQLSTATE = re.compile(rb"^psql:<stdin>:([0-9]{1,3}): ERROR:[ \t]+([0-9A-Z]{5})[ \t\r]*$", re.M)
_TIMEOUT_CODES: dict[str, ResultCode] = {"55P03": "lock_timeout", "57014": "statement_timeout"}


def _catalog_sql() -> bytes:
    # Only the built-in public fixture is supported. No lease text reaches this query.
    entries = []
    for name, query in (QUERIES | {"features": FEATURES}).items():
        sql = (SCOPED + query).replace("%s", "ARRAY['public']::text[]")
        entries.append(
            f"'{name}', (SELECT COALESCE(json_agg(entry), '[]'::json) FROM ({sql}) AS entry)"
        )
    return ("""
        SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY;
        SET LOCAL search_path = pg_catalog;
        SET LOCAL statement_timeout = '5s';
        SELECT json_build_object(
            'major', current_setting('server_version_num')::integer / 10000,
        """ + ",\n".join(entries) + ");").encode()


_CATALOG_SQL = _catalog_sql()


class GuestError(Exception):
    """The guest could not safely complete its rehearsal."""


class GuestDeadline(GuestError):
    """The guest exceeded its allocated wall-clock time."""


class CleanupError(GuestError):
    """The host could not confirm removal and must stop starting guests."""


@dataclass(slots=True)
class Guest:
    name: str
    deadline: float

    def command(
        self, args: list[str], *, data: bytes | None = None, timeout: float | None = None,
    ) -> subprocess.CompletedProcess:
        remaining = self.deadline - monotonic() if timeout is None else timeout
        if remaining <= 0:
            raise GuestDeadline("Guest deadline elapsed")
        env = {key: value for key, value in os.environ.items() if key != "RUNNER_TOKEN"}
        return subprocess.run(
            args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            timeout=remaining, check=False,
        )

    def ready(self) -> None:
        while self.command(
            ["docker", "exec", self.name, "rehearsal-guest", "ready"],
        ).returncode != 0:
            state = self.command([
                'docker', 'inspect', '--format', '{{.State.Running}}', self.name,
            ])
            if state.returncode or state.stdout.strip() != b'true':
                raise GuestError('Guest exited before becoming ready')
            sleep(0.2)

    def sql(self, mode: str, data: bytes) -> subprocess.CompletedProcess:
        return self.command(
            ["docker", "exec", "-i", self.name, "rehearsal-guest", mode], data=data,
        )

    def trusted_sql(self, data: bytes) -> bytes:
        result = self.sql("bootstrap", data)
        if result.returncode != 0:
            raise GuestError("Guest setup or catalog query failed")
        return result.stdout

    def manifest(self) -> dict:
        catalog = json.loads(self.trusted_sql(_CATALOG_SQL))
        return manifest_from_catalog(
            ["public"], catalog["major"], catalog, catalog["features"],
        )

    def remove(self) -> None:
        try:
            result = self.command(["docker", "rm", "-f", self.name], timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            raise CleanupError("Guest removal could not be confirmed") from None
        if result.returncode and b"No such container" not in result.stderr:
            raise CleanupError("Guest removal could not be confirmed")


def _migration_stdin(lease: SandboxLease) -> tuple[bytes, list[tuple[int, int]]]:
    """Frame verified v1 grammar one statement per psql input line."""
    lines = []
    locations = []
    for file in lease.files:
        for index, statement in enumerate(file.sql_text.split(";")[:-1], 1):
            # V1 permits no strings, quoted names, or comments whose whitespace could matter.
            lines.append(" ".join(statement.split()) + ";\n")
            locations.append((file.sequence, index))
    return "".join(lines).encode("utf-8"), locations


def _sql_error(stderr: bytes, locations: list[tuple[int, int]]) -> dict:
    match = _SQLSTATE.search(stderr)
    if match is None:
        return {"error_code": "sql_error"}
    number, code = match.groups()
    sqlstate = code.decode("ascii")
    error: dict = {"error_code": _TIMEOUT_CODES.get(sqlstate, "sql_error"), "sqlstate": sqlstate}
    line = int(number)
    if 1 <= line <= len(locations):
        error["file_sequence"], error["statement_index"] = locations[line - 1]
    return error


def _column_shapes(tables) -> dict:
    return {
        (table.schema, table.name): [
            (column.name, column.data_type, column.nullable, column.has_default)
            for column in table.columns
        ]
        for table in tables
    }


def run_guest(
    lease: SandboxLease, image: str, fixture: bytes, deadline: float,
) -> RehearsalOutcome:
    guest = Guest(f"mg-rehearsal-{uuid4().hex}", deadline)
    command = docker_run_args(image, name=guest.name, labels=(
        "com.migrationguard.kind=rehearsal",
        f"com.migrationguard.sandbox-run={lease.sandbox_run_id}",
        f"com.migrationguard.lease={lease.lease_id}",
    ))
    try:
        if guest.command(command).returncode != 0:
            raise GuestError("Guest could not start")
        guest.ready()
        guest.trusted_sql(fixture)
        baseline = canonicalize_manifest(json.dumps(guest.manifest()).encode())
        if baseline.sha256 != lease.baseline_sha256:
            return RehearsalOutcome(
                status="ERROR", error_code="baseline_mismatch",
                baseline_schema_sha256=baseline.sha256,
            )

        before = json.loads(baseline.canonical_bytes)
        projection = project_migration(lease.files, before)
        before_checks = json.loads(guest.trusted_sql(_INVARIANTS))
        guest.trusted_sql(_SETUP)
        bundle, locations = _migration_stdin(lease)
        result = guest.sql("migrate", bundle)
        if result.returncode not in (0, 3):
            raise GuestError("The migration session could not complete")

        final = canonicalize_manifest(json.dumps(guest.manifest()).encode())
        after = json.loads(final.canonical_bytes)
        diff = rehearsal_diff(before, after, projection)
        observed = {
            "baseline_schema_sha256": baseline.sha256,
            "final_schema_sha256": final.sha256,
            "schema_diff": diff,
        }
        if result.returncode == 3:
            return RehearsalOutcome(status="FAILED", **_sql_error(result.stderr, locations),
                                    **observed)

        after_checks = json.loads(guest.trusted_sql(_INVARIANTS))
        invariants = {
            "schema_matches": _column_shapes(projection.tables)
            == _column_shapes(Catalog(after, None).tables.values()),
            "fixture_integrity": after_checks["fixture_integrity"],
            "row_count_preserved": before_checks["row_counts"] == after_checks["row_counts"],
        }
        status = "PASSED" if all(invariants.values()) else "FAILED"
        return RehearsalOutcome(
            status=status, error_code=None if status == "PASSED" else "invariant_failed",
            invariants=invariants, **observed,
        )
    finally:
        guest.remove()
