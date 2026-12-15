"""Measure three real guest lifetimes and verify removal after success and failure."""

import argparse
import json
import subprocess
from pathlib import Path
from time import monotonic
from uuid import uuid4

from app.api.schemas.internal_runner import SandboxLease

from infra.deploy.rehearsal_guest import docker_run_args
from tools.runner_controller import controller
from tools.runner_controller.runtime import Guest, run_guest
from tools.runner_controller.tests.test_controller import lease_payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    inspected = json.loads(subprocess.check_output(["docker", "image", "inspect", args.image]))[0]
    digest = inspected["Id"]
    fixture = (controller._ROOT / controller.RECIPES["shopsphere-v1"].bootstrap_path).read_bytes()
    seed = Guest(f"mg-performance-seed-{uuid4().hex}", monotonic() + 60)
    try:
        assert seed.command(docker_run_args(digest, name=seed.name)).returncode == 0
        seed.ready()
        seed.trusted_sql(fixture)
        baseline = seed.manifest()
    finally:
        seed.remove()
    config = controller.Config("https://fixture.invalid", "fixture-only", uuid4(),
                               "fixture/guest@" + digest)
    samples = []
    for sql, expected in (
        ("ALTER TABLE public.users ADD COLUMN note text;", "PASSED"),
        ("ALTER TABLE public.users DROP COLUMN email;", "PASSED"),
        ("ALTER TABLE public.users DROP COLUMN id RESTRICT;", "FAILED"),
    ):
        lease = SandboxLease.model_validate_json(json.dumps(
            lease_payload(baseline, config=config, sql=sql),
        ))
        start = monotonic()
        outcome = run_guest(lease, digest, fixture, start + 60)
        elapsed = monotonic() - start
        remaining = subprocess.check_output([
            "docker", "ps", "-aq", "--filter", f"label=com.migrationguard.lease={lease.lease_id}",
        ]).strip()
        samples.append({"status": outcome.status, "duration_s": elapsed,
                        "remaining_guests": len(remaining.splitlines()) if remaining else 0})
        assert outcome.status == expected and not remaining and elapsed <= 60
    args.output.write_text(json.dumps({
        "runner": {"samples": samples, "target_max_s": 60, "target_remaining_guests": 0,
                   "image_id": digest, "scope": "real Docker guest runtime, local fixture lease"},
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
