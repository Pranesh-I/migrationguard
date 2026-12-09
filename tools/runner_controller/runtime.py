"""Run a single rehearsal in the local container runtime."""

import json
import os
import subprocess
from dataclasses import dataclass
from time import monotonic, sleep
from uuid import uuid4

from app.analysis.schema import canonicalize_manifest
from app.api.schemas.internal_runner import SandboxLease
from infra.deploy.rehearsal_guest import docker_run_args
from tools.collector.collect import FEATURES, QUERIES, SCOPED, manifest_from_catalog

_SETUP = b"""
CREATE ROLE rehearsal LOGIN;
REVOKE TEMPORARY ON DATABASE postgres FROM PUBLIC;
ALTER TABLE public.users OWNER TO rehearsal;
"""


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
            raise GuestError("Guest deadline elapsed")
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


def run_guest(lease: SandboxLease, image: str, fixture: bytes, deadline: float) -> int:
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
            raise GuestError("Guest baseline differs from the lease")
        guest.trusted_sql(_SETUP)
        bundle = b"\n".join(file.sql_text.encode("utf-8") for file in lease.files)
        result = guest.sql("migrate", bundle)
        if result.returncode not in (0, 3):
            raise GuestError("The migration session could not complete")
        return result.returncode
    finally:
        guest.remove()
