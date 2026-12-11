"""Verify the built rehearsal guest and its launcher against the Docker runtime."""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LAUNCHER = ROOT / "infra/deploy/rehearsal_guest.py"
STATE = "/var/lib/postgresql/data"


def run(*command, stdin=None, check=True):
    return subprocess.run(
        command, input=stdin, capture_output=True, text=True,
        encoding="utf-8", check=check, timeout=30,
    )


def docker(*command, **options):
    return run("docker", *command, **options)


def wait_until_ready(guest):
    until = time.monotonic() + 20
    while time.monotonic() < until:
        ready = docker("exec", guest, "rehearsal-guest", "ready", check=False)
        if ready.returncode == 0:
            return
        if docker("inspect", guest, check=False).returncode:
            raise AssertionError("Guest exited before it was ready")
        time.sleep(0.2)
    raise AssertionError("Guest readiness timeout")


def verify_isolation(guest):
    [container] = json.loads(docker("inspect", guest).stdout)
    host = container["HostConfig"]
    assert container["Config"]["User"] == "70:70"
    assert host["NetworkMode"] == "none"
    assert not host["PortBindings"] and not host["PublishAllPorts"]
    assert host["IpcMode"] == "none"
    assert host["ReadonlyRootfs"] and not host["Privileged"] and host["AutoRemove"]
    assert host["CapDrop"] == ["ALL"] and not host["CapAdd"]
    assert host["SecurityOpt"] == ["no-new-privileges=true"]
    assert host["Memory"] == host["MemorySwap"] == 512 * 1024**2
    assert host["NanoCpus"] == 10**9 and host["PidsLimit"] == 128
    assert not host.get("Binds") and not host.get("Mounts")
    assert all(mount["Type"] == "tmpfs" and mount["Destination"] == STATE
               for mount in container["Mounts"])
    [tmpfs] = host["Tmpfs"]
    assert tmpfs == STATE
    assert {"noexec", "nosuid", "nodev", "size=256m"} <= set(host["Tmpfs"][STATE].split(","))
    assert docker("exec", guest, "id", "-u").stdout.strip() == "70"
    assert docker("exec", guest, "stat", "-f", "-c", "%T", STATE).stdout.strip() == "tmpfs"
    assert not docker("port", guest).stdout.strip()
    tcp = docker("exec", guest, "pg_isready", "-h", "127.0.0.1", "-q", check=False)
    assert tcp.returncode == 2, tcp.stderr


def verify_database(guest):
    def sql(mode, text, *, check=True):
        return docker("exec", "-i", guest, "rehearsal-guest", mode, stdin=text, check=check)

    version = sql("bootstrap", "SHOW server_version_num;").stdout.strip()
    assert 160000 <= int(version) < 170000
    sql("bootstrap", """
        CREATE ROLE rehearsal LOGIN;
        CREATE TABLE public.users (id bigint);
        ALTER TABLE public.users OWNER TO rehearsal;
    """)
    settings = sql("migrate", """
        SELECT current_user, current_setting('search_path'),
            current_setting('statement_timeout'), current_setting('lock_timeout'),
            inet_server_addr() IS NULL;
    """).stdout.strip()
    assert settings == "rehearsal|pg_catalog|15s|2s|t", settings
    rollback = sql("migrate", """
        ALTER TABLE public.users ADD COLUMN rolled_back text;
        ALTER TABLE public.users RENAME COLUMN absent TO renamed;
    """, check=False)
    assert rollback.returncode == 3, rollback.stderr
    absent = sql("bootstrap", """
        SELECT count(*) FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'users' AND column_name = 'rolled_back';
    """).stdout.strip()
    assert absent == "0"
    sql("migrate", "ALTER TABLE public.users ADD COLUMN note text;")
    present = sql("bootstrap", """
        SELECT data_type FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'users' AND column_name = 'note';
    """).stdout.strip()
    assert present == "text"
    denied = sql("migrate", "CREATE ROLE unexpected;", check=False)
    assert denied.returncode == 3 and denied.stderr.strip().endswith("ERROR:  42501")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    args = parser.parse_args()
    guest = run(sys.executable, str(LAUNCHER), args.image).stdout.strip()
    try:
        wait_until_ready(guest)
        verify_isolation(guest)
        verify_database(guest)
    except subprocess.CalledProcessError as error:
        print(error.stderr, file=sys.stderr)
        raise
    finally:
        docker("rm", "-f", guest, check=False)
    assert docker("inspect", guest, check=False).returncode != 0
    print("Guest passed isolation, PostgreSQL socket, restricted role, and rollback checks")


if __name__ == "__main__":
    main()
