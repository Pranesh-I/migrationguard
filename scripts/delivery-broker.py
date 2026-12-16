"""Start a disposable VMware executor only for trusted main delivery jobs.

Run on the operator's Windows management host. GitHub CLI credentials never
enter the VM; only a short-lived runner-registration token is forwarded.
"""

import argparse
import json
import logging
import re
import subprocess
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import sleep

REPOSITORY = "Pranesh-I/migrationguard"


def gh(path, *, method="GET"):
    result = subprocess.run(
        ["gh", "api", "--method", method, path], capture_output=True, check=True, timeout=30
    )
    return json.loads(result.stdout) if result.stdout.strip() else None


def queued():
    runs = gh(f"repos/{REPOSITORY}/actions/runs?status=in_progress&per_page=30")["workflow_runs"]
    runs += gh(f"repos/{REPOSITORY}/actions/runs?status=queued&per_page=30")["workflow_runs"]
    for run in runs:
        if (
            run["path"] != ".github/workflows/deploy.yml"
            or run["head_branch"] != "main"
            or (run.get("head_repository") or {}).get("full_name") != REPOSITORY
            or run["event"] not in {"workflow_run", "workflow_dispatch"}
        ):
            continue
        compare = gh(f"repos/{REPOSITORY}/compare/{run['head_sha']}...main")
        if compare["merge_base_commit"]["sha"] != run["head_sha"]:
            continue
        if run["event"] == "workflow_dispatch":
            reviews = gh(f"repos/{REPOSITORY}/actions/runs/{run['id']}/approvals")
            if not any(
                review["state"] == "approved"
                and review["user"]["login"] == "Pranesh-I"
                and any(env["name"] == "production" for env in review["environments"])
                for review in reviews
            ):
                continue
        jobs = gh(
            f"repos/{REPOSITORY}/actions/runs/{run['id']}/attempts/"
            f"{run['run_attempt']}/jobs?per_page=100"
        )["jobs"]
        for job in jobs:
            expected = "deliver-staging" if run["event"] == "workflow_run" else "deliver-production"
            if job["status"] != "queued" or job["name"] != expected:
                continue
            labels = [
                label for label in job["labels"] if label.startswith("migrationguard-delivery-")
            ]
            prefix = f"migrationguard-delivery-{run['id']}-{run['run_attempt']}-"
            if len(labels) == 1 and re.fullmatch(re.escape(prefix) + r"[a-f0-9]{24}", labels[0]):
                return run, labels[0]
    return None


def vm(config, command, *args):
    path = Path(config["vmx"]).resolve()
    if not path.is_relative_to(Path(config["workspace"]).resolve()) or path.suffix != ".vmx":
        raise ValueError("Executor VM lies outside its task-owned workspace")
    return subprocess.run(
        [config["vmrun"], "-T", "ws", command, str(path), *args],
        capture_output=True,
        check=True,
        timeout=120,
    )


def execute(config, run, label):
    name = f"mg-delivery-{run['id']}-{run['run_attempt']}"
    token = gh(f"repos/{REPOSITORY}/actions/runners/registration-token", method="POST")["token"]
    vm(config, "revertToSnapshot", "delivery-clean")
    vm(config, "start", "nogui")
    ssh = [
        "ssh",
        "-F",
        "NUL",
        "-i",
        config["admin_key"],
        "-o",
        "UserKnownHostsFile=" + config["known_hosts"],
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=5",
        "mg-admin@192.168.112.14",
    ]
    try:
        for attempt in range(40):
            ready = subprocess.run(
                ssh + ["test -f /var/lib/migrationguard-executor-ready"],
                capture_output=True,
                timeout=8,
                check=False,
            )
            if ready.returncode == 0:
                break
            sleep(3)
        else:
            raise RuntimeError("Executor did not boot")
        payload = json.dumps({"label": label, "name": name, "registration_token": token}).encode()
        subprocess.run(
            ssh
            + ["sudo -H -u mg-actions python3 /usr/local/lib/migrationguard/run-delivery-once.py"],
            input=payload,
            capture_output=True,
            timeout=1950,
            check=True,
        )
    finally:
        try:
            vm(config, "stop", "soft")
        except subprocess.SubprocessError:
            vm(config, "stop", "hard")
        vm(config, "revertToSnapshot", "delivery-clean")
        runners = gh(f"repos/{REPOSITORY}/actions/runners?per_page=100")["runners"]
        for runner in runners:
            if runner["name"] == name:
                gh(f"repos/{REPOSITORY}/actions/runners/{runner['id']}", method="DELETE")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--log", type=Path, help="Rotate operator status logs at 1 MiB, three backups"
    )
    args = parser.parse_args()
    logger = logging.getLogger("delivery-broker")
    logger.setLevel(logging.INFO)
    handler = (
        RotatingFileHandler(args.log, maxBytes=1024 * 1024, backupCount=3)
        if args.log
        else logging.StreamHandler()
    )
    logger.addHandler(handler)
    config = json.loads(args.config.read_text())
    while True:
        try:
            job = queued()
            if job and not args.dry_run:
                execute(config, *job)
            logger.info(
                json.dumps({"status": "eligible_job" if job else "idle", "dry_run": args.dry_run}),
            )
        except Exception as error:
            logger.error(json.dumps({"status": "broker_error", "type": type(error).__name__}))
        if args.once:
            return
        sleep(20)


if __name__ == "__main__":
    main()
