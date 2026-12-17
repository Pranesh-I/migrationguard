"""Verify the running rehearsal isolation profile and platform separation."""

import argparse
import json
import os
import stat
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, time_ns
from uuid import uuid4

from infra.deploy.rehearsal_guest import docker_run_args
from tools.runner_controller.cleanup import (
    EXPIRY_LABEL,
    KIND_LABEL,
    LEASE_LABEL,
    NAME_PREFIX,
    SANDBOX_LABEL,
    CleanupError,
    run_command,
    sweep_expired,
)
from tools.runner_controller.runtime import Guest, GuestError

_STATE = "/var/lib/postgresql/data"
_PLATFORM_SERVICES = {"web", "api", "worker", "dispatcher", "platform-db", "redis"}
_PLATFORM_VOLUMES = {"platform-db": "/var/lib/postgresql/data", "redis": "/data"}
_DOCKER_ENV = {
    "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY", "DOCKER_CONFIG",
}
_MEMORY = 512 * 1024**2
_TMPFS = 256 * 1024**2
_PIDS = 128


class AuditError(RuntimeError):
    """A required deployment control could not be verified."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AuditError(message)


def _docker(*args: str) -> bytes:
    try:
        result = run_command(["docker", *args], timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise AuditError("Docker inspection did not complete") from None
    _require(result.returncode == 0, "Docker inspection failed")
    return result.stdout


def verify_engine(info: dict) -> None:
    options = {option.split(",", 1)[0] for option in info.get("SecurityOptions") or ()}
    _require("name=rootless" in options, "Docker Engine must run in rootless mode")
    _require("name=seccomp" in options, "The Docker seccomp profile is required")
    _require(
        info.get("CgroupVersion") == "2" and info.get("CgroupDriver") == "systemd",
        "Rootless Docker requires systemd and cgroup v2 for resource quotas",
    )


@contextmanager
def controller_slot():
    """Hold the dedicated runner account's only controller slot across guest lifetimes."""
    _require(sys.platform == "linux" and os.geteuid() != 0,
             "Run the controller as an unprivileged Linux account")
    import fcntl

    directory = os.environ.get("XDG_RUNTIME_DIR")
    _require(bool(directory), "XDG_RUNTIME_DIR is required for the controller lock")
    lock_path = Path(directory) / "migrationguard-rehearsal.lock"
    try:
        metadata = lock_path.parent.stat()
        _require(
            stat.S_ISDIR(metadata.st_mode) and metadata.st_uid == os.geteuid()
            and not metadata.st_mode & 0o077,
            "The runner runtime directory must be private to the controller account",
        )
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise
    except OSError:
        raise AuditError("The controller slot is unavailable or already in use") from None
    try:
        yield
    finally:
        os.close(fd)


def _inspect_guest(guest: Guest) -> None:
    [container] = json.loads(_docker("container", "inspect", guest.name))
    host = container["HostConfig"]
    _require(
        host["NetworkMode"] == "none" and not host["PortBindings"] and not host["PublishAllPorts"],
        "Guest network or port publishing is enabled",
    )
    _require(
        container["Config"]["User"] == "70:70" and host["ReadonlyRootfs"]
        and not host["Privileged"] and host["AutoRemove"] and host["IpcMode"] == "none"
        and host["CapDrop"] == ["ALL"] and not host["CapAdd"]
        and host["CgroupnsMode"] == "private"
        and host["SecurityOpt"] == ["no-new-privileges=true"],
        "Guest privilege isolation differs from the approved profile",
    )
    _require(
        not host.get("Binds") and not host.get("Mounts") and not host.get("Devices")
        and set(host.get("Tmpfs") or ()) == {_STATE}
        and all(mount["Type"] == "tmpfs" and mount["Destination"] == _STATE
                for mount in container["Mounts"]),
        "Guest has an unexpected filesystem or device mount",
    )
    _require(
        {"noexec", "nosuid", "nodev"} <= set(host["Tmpfs"][_STATE].split(",")),
        "Guest tmpfs is missing restrictive mount options",
    )


def verify_limits(memory: int, swap: int, pids: int, cpu: bytes, tmpfs: int) -> None:
    quota, period = cpu.split()
    _require(
        memory == _MEMORY and swap == 0 and pids == _PIDS
        and quota.isdigit() and period.isdigit() and 0 < int(quota) == int(period),
        "Effective guest CPU, memory, swap, or process quota differs from the profile",
    )
    _require(tmpfs == _TMPFS, "Effective tmpfs capacity differs from the profile")


def _effective_guest(guest: Guest) -> None:
    def inside(*command: str) -> bytes:
        result = guest.command(["docker", "exec", guest.name, *command])
        _require(result.returncode == 0, "Guest kernel checks could not complete")
        return result.stdout.strip()

    _require(inside("id", "-u") == b"70", "The guest process is not running as UID 70")
    _require(inside("ls", "/sys/class/net") == b"lo", "Guest has a non-loopback interface")
    status = inside("cat", "/proc/self/status")
    fields = dict(line.split(b":", 1) for line in status.splitlines() if b":" in line)
    _require(
        fields[b"NoNewPrivs"].strip() == b"1" and int(fields[b"CapEff"].strip(), 16) == 0
        and fields[b"Seccomp"].strip() == b"2",
        "Guest capabilities, privilege escalation, or seccomp do not match the profile",
    )
    _require(inside("stat", "-f", "-c", "%T", _STATE) == b"tmpfs",
             "The guest data path is not backed by tmpfs")
    size, blocks = map(int, inside("stat", "-f", "-c", "%S %b", _STATE).split())
    memory, swap, pids, cpu, period = inside(
        "cat", "/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.swap.max",
        "/sys/fs/cgroup/pids.max", "/sys/fs/cgroup/cpu.max",
    ).split()
    verify_limits(int(memory), int(swap), int(pids), cpu + b" " + period, size * blocks)


def _database_role(guest: Guest) -> None:
    guest.trusted_sql(b"""
        CREATE ROLE rehearsal LOGIN;
        CREATE TABLE public.users (id integer);
        CREATE TABLE public.audit_protected (id integer);
        ALTER TABLE public.users OWNER TO rehearsal;
    """)
    allowed = guest.sql("migrate", b"""
        SELECT current_user, inet_server_addr() IS NULL,
            current_setting('statement_timeout'), current_setting('lock_timeout');
        ALTER TABLE public.users ADD COLUMN note text;
    """)
    _require(allowed.returncode == 0 and allowed.stdout.strip() == b"rehearsal|t|15s|2s",
             "The migration role, Unix socket, or database timeouts did not match")
    denied = guest.sql("migrate", b"ALTER TABLE public.audit_protected ADD COLUMN note text;")
    _require(denied.returncode == 3 and denied.stderr.strip().endswith(b"ERROR:  42501"),
             "The migration role could alter an unowned table")


def audit_guest(image: str) -> None:
    """Run trusted probes in the exact pinned image and remove the disposable guest."""
    guest = Guest(f"{NAME_PREFIX}{uuid4().hex}", monotonic() + 60)
    expiry = time_ns() // 1_000_000 + 60_000
    command = docker_run_args(image, name=guest.name, labels=(
        f"{KIND_LABEL}=rehearsal", f"{SANDBOX_LABEL}={uuid4()}", f"{LEASE_LABEL}={uuid4()}",
        f"{EXPIRY_LABEL}={expiry}",
    ))
    try:
        _require(guest.command(command).returncode == 0, "Audit guest could not start")
        guest.ready()
        _inspect_guest(guest)
        _effective_guest(guest)
        _database_role(guest)
    except (GuestError, KeyError, TypeError, ValueError, OSError, subprocess.TimeoutExpired):
        raise AuditError("Audit guest did not complete its required checks") from None
    finally:
        guest.remove()


def verify_runner_engine() -> None:
    verify_engine(json.loads(_docker("info", "--format", "{{json .}}")))
    endpoint = os.environ.get("DOCKER_HOST") if not os.environ.get("DOCKER_CONTEXT") else None
    if not endpoint:
        endpoint = _docker(
            "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}',
        ).decode("utf-8").strip()
    _require(endpoint.startswith("unix:///"), "Use a local Unix socket for runner Docker")
    try:
        socket = Path(endpoint.removeprefix("unix://")).stat()
    except OSError:
        raise AuditError("Runner Docker socket is unavailable") from None
    _require(
        stat.S_ISSOCK(socket.st_mode) and socket.st_uid == os.geteuid(),
        "The runner account must own its Docker socket",
    )


def audit_runner(image: str) -> dict:
    verify_runner_engine()
    _require(sweep_expired().active == 0, "An earlier rehearsal guest remains active")
    audit_guest(image)
    return {
        "verified_at": datetime.now(UTC).isoformat(), "profile": "postgres16-v1",
        "image_digest": image.rsplit("@", 1)[-1], "rootless": True,
        "controls": ["guest_isolation", "effective_quotas", "restricted_database_role",
                     "single_controller_slot", "guest_cleanup"],
    }


def verify_platform_container(container: dict, service: str) -> None:
    host = container["HostConfig"]
    env_names = {item.partition("=")[0] for item in container["Config"].get("Env") or ()}
    _require(
        not host["Privileged"] and not host.get("Devices") and not host.get("DeviceRequests")
        and not host.get("VolumesFrom") and not host.get("CapAdd")
        and host.get("NetworkMode") != "host" and host.get("PidMode") != "host"
        and host.get("IpcMode") != "host"
        and not (_DOCKER_ENV | {"RUNNER_TOKEN"}) & env_names,
        "A platform service has unsafe privileges, host namespaces, or Docker settings",
    )
    mounts = container["Mounts"]
    for mount in mounts:
        if service in {"api", "github-reconciler", "redis"} and mount["Type"] == "bind":
            destination = (
                "/run/secrets/redis_config" if service == "redis" else "/run/secrets/github_app_key"
            )
            source = Path(mount["Source"])
            _require(mount["Destination"] == destination and not mount.get("RW", True)
                     and source.is_file() and not source.is_symlink()
                     and not source.stat().st_mode & 0o077,
                     "An operational secret is not a restricted read-only regular file")
            continue
        if service == "web" and mount["Type"] == "bind":
            destination = mount["Destination"]
            source = Path(mount["Source"])
            approved = {"/run/secrets/tls_cert", "/run/secrets/tls_key",
                        "/etc/nginx/templates/default.conf.template"}
            _require(destination in approved and not mount.get("RW", True)
                     and source.is_file() and not source.is_symlink(),
                     "The web TLS mount is not an approved read-only regular file")
            if destination == "/run/secrets/tls_key":
                _require(not source.stat().st_mode & 0o077, "TLS key permissions are too broad")
            if destination.endswith("default.conf.template"):
                expected = Path(__file__).resolve().parents[2] / "infra/deploy/https.conf.template"
                _require(source.read_bytes() == expected.read_bytes(), "TLS proxy config differs")
            continue
        _require(mount["Type"] == "volume"
                 and mount["Destination"] == _PLATFORM_VOLUMES.get(service),
                 "A platform service has an unreviewed mount")
        [volume] = json.loads(_docker("volume", "inspect", mount["Name"]))
        _require(volume["Driver"] == "local" and not volume.get("Options"),
                 "A platform volume uses an unreviewed driver or mount options")


def audit_platform(project: str) -> dict:
    services = set()
    ids = _docker("ps", "-q", "--filter", f"label=com.docker.compose.project={project}").split()
    for identifier in ids:
        [container] = json.loads(_docker("container", "inspect", identifier.decode("ascii")))
        labels = container["Config"].get("Labels") or {}
        service = labels.get("com.docker.compose.service")
        if service not in _PLATFORM_SERVICES:
            continue
        _require(
            labels.get("com.docker.compose.project") == project and container["State"]["Running"],
            "Platform inventory changed during inspection",
        )
        verify_platform_container(container, service)
        _docker(
            "exec", identifier.decode("ascii"), "sh", "-ec",
            "test ! -S /var/run/docker.sock && test ! -S /run/docker.sock",
        )
        services.add(service)
    _require(services == _PLATFORM_SERVICES, "Required platform services are not all running")
    return {"verified_at": datetime.now(UTC).isoformat(), "platform_services": sorted(services)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--image", help="approved guest repository reference by digest")
    mode.add_argument("--platform-project", help="running Compose project to inspect")
    args = parser.parse_args()
    try:
        if args.image:
            _require("@" in args.image, "Use a guest registry reference by digest for the audit")
            with controller_slot():
                evidence = audit_runner(args.image)
        else:
            evidence = audit_platform(args.platform_project)
    except (AuditError, CleanupError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except (ValueError, TypeError, KeyError):
        print("Audit metadata is invalid", file=sys.stderr)
        return 1
    print(json.dumps(evidence, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
