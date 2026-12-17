"""Stream signed, age-encrypted PostgreSQL backups; restore only to clean targets."""

import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import selectors
import shutil
import stat
import struct
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Timer
from time import monotonic
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

MAGIC = b"MGBAK01\n"
IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}")
BACKUP_ID = re.compile(r"mg-(staging|production)-\d{8}T\d{6}Z-[a-f0-9]{32}")
COMMON = {"version", "environment", "container", "database", "user", "runtime_dir", "timeout"}
SOURCE = {"repository", "recipient", "signing_key", "retention_days"}
PAYLOAD = {
    "version",
    "backup_id",
    "environment",
    "snapshot_at",
    "completed_at",
    "revision",
    "postgres_major",
    "recipient",
    "sha256",
    "bytes",
    "backup_seconds",
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def protected(path, *, secret=True, directory=False):
    path = Path(path)
    metadata = path.lstat()
    if (
        stat.S_ISLNK(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) & (0o077 if secret else 0o022)
        or (directory and not stat.S_ISDIR(metadata.st_mode))
        or (not directory and not stat.S_ISREG(metadata.st_mode))
    ):
        raise ValueError("Expected an owner-restricted, nonsymlink path")
    # A protected leaf inside a writable parent can be substituted before use.
    for parent in path.absolute().parents:
        current = parent.stat()
        if current.st_uid not in {0, os.geteuid()} or current.st_mode & 0o022:
            # Shared sticky tmpfs roots are safe for an owner-private child.
            if not (current.st_uid == 0 and current.st_mode & stat.S_ISVTX):
                raise ValueError("Unsafe writable parent directory")
    return path


def load_config(path, *, source):
    value = json.loads(protected(path).read_text())
    if set(value) != COMMON | (SOURCE if source else {"role"}):
        raise ValueError("Unexpected backup configuration")
    if value["version"] != 1 or value["environment"] not in {"staging", "production"}:
        raise ValueError("Invalid environment identity")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", value["container"]):
        raise ValueError("Invalid database container identity")
    for name in ["database", "user"] + ([] if source else ["role"]):
        if not IDENTIFIER.fullmatch(value[name]):
            raise ValueError("Invalid database identifier")
    if type(value["timeout"]) is not int or not 30 <= value["timeout"] <= 3600:
        raise ValueError("Invalid backup timeout")
    for field in ["runtime_dir"] + (["repository", "signing_key"] if source else []):
        if not Path(value[field]).is_absolute():
            raise ValueError("Backup paths must be absolute")
    runtime = protected(value["runtime_dir"], directory=True)
    if (
        subprocess.check_output(
            ["findmnt", "--noheadings", "--output", "FSTYPE", "--target", str(runtime)],
            timeout=10,
        ).strip()
        != b"tmpfs"
    ):
        raise ValueError("Plaintext working files require a private tmpfs directory")
    if source:
        protected(value["repository"], directory=True)
        protected(value["signing_key"])
        if not re.fullmatch(r"age1[0-9a-z]{58}", value["recipient"]):
            raise ValueError("Expected one native age public recipient")
        if type(value["retention_days"]) is not int or not 1 <= value["retention_days"] <= 3650:
            raise ValueError("Invalid retention policy")
    return value


def child_env():
    return {
        key: value
        for key, value in os.environ.items()
        if key
        in {
            "PATH",
            "HOME",
            "DOCKER_HOST",
            "DOCKER_CONFIG",
            "XDG_RUNTIME_DIR",
        }
    }


def docker(config, *args):
    return ["docker", "exec", "-i", config["container"], *args]


def run(args, *, data=None, timeout=60):
    result = subprocess.run(
        args,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=child_env(),
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("Backup operation failed; inspect private operator diagnostics")
    return result.stdout


def inspect_target(config, *, restoring=False):
    raw = run(["docker", "inspect", "--format", "{{json .Config.Labels}}", config["container"]])
    labels = json.loads(raw) or {}
    if labels.get("com.docker.compose.service") != "platform-db":
        raise ValueError("Expected an explicitly labelled platform database")
    if restoring and labels.get("com.migrationguard.restore-target") != "true":
        raise ValueError("Restore requires a separate, explicitly labelled target")


def psql(config):
    return docker(
        config,
        "psql",
        "--no-psqlrc",
        "--no-password",
        "-qAt",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        config["user"],
        "-d",
        config["database"],
    )


def query(config, sql):
    return run(psql(config), data=sql.encode()).decode().strip()


def read_line(process, timeout):
    deadline = monotonic() + timeout
    buffer = b""
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while b"\n" not in buffer:
            if len(buffer) > 8192 or monotonic() >= deadline:
                raise RuntimeError("Snapshot acquisition timed out")
            if not selector.select(max(0, deadline - monotonic())):
                raise RuntimeError("Snapshot acquisition timed out")
            block = os.read(process.stdout.fileno(), 8192)
            if not block:
                raise RuntimeError("Snapshot acquisition failed")
            buffer += block
    return buffer.split(b"\n", 1)[0]


@contextmanager
def snapshot(config):
    process = subprocess.Popen(
        psql(config),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=child_env(),
        bufsize=0,
    )
    try:
        process.stdin.write(
            b"SET statement_timeout='45s';\n"
            b"DO $$BEGIN PERFORM pg_advisory_lock(7282082); END$$;\n"
            b"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
            b"SELECT json_build_object('snapshot',pg_export_snapshot(),"
            b"'snapshot_at',clock_timestamp(),'revision',"
            b"(SELECT version_num FROM migration_meta.alembic_version),"
            b"'postgres_major',current_setting('server_version_num')::int/10000);\n"
        )
        process.stdin.flush()
        point = json.loads(read_line(process, 55))
        if not re.fullmatch(r"[0-9A-Fa-f-]{1,128}", point["snapshot"]) or not re.fullmatch(
            r"[a-z0-9_]{1,128}", point["revision"]
        ):
            raise ValueError("Invalid backup snapshot metadata")
        yield point
    finally:
        try:
            if process.poll() is None:
                process.stdin.write(b"ROLLBACK;\n\\q\n")
                process.stdin.close()
            process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait()
        process.stdout.close()


def private_json(path, value):
    with path.open("xb") as stream:
        stream.write(canonical(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(0o600)


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def signing_key(config):
    value = serialization.load_pem_private_key(protected(config["signing_key"]).read_bytes(), None)
    if not isinstance(value, Ed25519PrivateKey):
        raise ValueError("Expected an Ed25519 backup signing key")
    return value


def verified_receipt(folder, public_key, *, verify_ciphertext=True):
    protected(folder, directory=True)
    receipt = json.loads(protected(folder / "receipt.json").read_text())
    if set(receipt) != {"payload", "signature"} or set(receipt["payload"]) != PAYLOAD:
        raise ValueError("Unexpected backup receipt")
    public_key.verify(
        base64.b64decode(receipt["signature"], validate=True), canonical(receipt["payload"])
    )
    payload = receipt["payload"]
    if (
        not BACKUP_ID.fullmatch(payload["backup_id"])
        or payload["backup_id"] != folder.name
        or payload["version"] != 1
        or payload["environment"] not in {"staging", "production"}
        or not payload["backup_id"].startswith("mg-" + payload["environment"] + "-")
        or not re.fullmatch(r"[a-f0-9]{64}", payload["sha256"])
        or type(payload["bytes"]) is not int
        or payload["bytes"] <= 0
        or not re.fullmatch(r"[a-z0-9_]{1,128}", payload["revision"])
        or type(payload["postgres_major"]) is not int
    ):
        raise ValueError("Invalid backup identity")
    for field in ("snapshot_at", "completed_at"):
        if datetime.fromisoformat(payload[field]).tzinfo is None:
            raise ValueError("Backup timestamps require timezone information")
    archive = protected(folder / "database.dump.age")
    if archive.stat().st_size != payload["bytes"] or (
        verify_ciphertext and sha256(archive) != payload["sha256"]
    ):
        raise ValueError("Backup ciphertext integrity differs")
    return payload


def prune(config, public_key):
    repository = Path(config["repository"])
    verified = []
    for folder in repository.iterdir():
        if not BACKUP_ID.fullmatch(folder.name) or not folder.name.startswith(
            "mg-" + config["environment"] + "-"
        ):
            continue
        try:
            payload = verified_receipt(folder, public_key)
            if {p.name for p in folder.iterdir()} != {"database.dump.age", "receipt.json"}:
                continue
            verified.append((datetime.fromisoformat(payload["completed_at"]), folder))
        except (InvalidSignature, ValueError, OSError, KeyError):
            continue  # Never delete an unverified, foreign or unexpected directory.
    verified.sort(reverse=True)
    cutoff = datetime.now(UTC) - timedelta(days=config["retention_days"])
    removed = 0
    for completed, folder in verified[2:]:  # Always retain at least two valid backups.
        if completed < cutoff and folder.resolve().parent == repository.resolve():
            (folder / "database.dump.age").unlink()
            (folder / "receipt.json").unlink()
            folder.rmdir()
            removed += 1
    return removed


def backup(config):
    inspect_target(config)
    repository = Path(config["repository"])
    key = signing_key(config)
    start = monotonic()
    identifier = f"mg-{config['environment']}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex}"
    temporary = repository / (".partial-" + uuid4().hex)
    temporary.mkdir(mode=0o700)
    dump = encrypt = None
    timer = None
    try:
        with snapshot(config) as point, tempfile.TemporaryFile(dir=config["runtime_dir"]) as errors:
            header = {
                "version": 1,
                "environment": config["environment"],
                "backup_id": identifier,
                **{k: v for k, v in point.items() if k != "snapshot"},
            }
            with (temporary / "database.dump.age").open("xb") as output:
                encrypt = subprocess.Popen(
                    ["age", "--encrypt", "--recipient", config["recipient"]],
                    stdin=subprocess.PIPE,
                    stdout=output,
                    stderr=errors,
                    env=child_env(),
                )
                dump = subprocess.Popen(
                    docker(
                        config,
                        "pg_dump",
                        "--no-password",
                        "--format=custom",
                        "--compress=6",
                        "--lock-wait-timeout=30s",
                        "--snapshot=" + point["snapshot"],
                        "-U",
                        config["user"],
                        "-d",
                        config["database"],
                    ),
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    env=child_env(),
                )

                def kill_pipeline():
                    for process in (dump, encrypt):
                        if process.poll() is None:
                            process.kill()

                timer = Timer(config["timeout"], kill_pipeline)
                timer.daemon = True
                timer.start()
                raw = canonical(header)
                encrypt.stdin.write(MAGIC + struct.pack(">I", len(raw)) + raw)
                shutil.copyfileobj(dump.stdout, encrypt.stdin, 65536)
                dump.stdout.close()
                encrypt.stdin.close()
                if dump.wait() or encrypt.wait():
                    raise RuntimeError("Encrypted backup pipeline failed")
                errors.seek(0, 2)
                if errors.tell():
                    raise RuntimeError("Backup produced diagnostics; operator review is required")
                output.flush()
                os.fsync(output.fileno())
        archive = temporary / "database.dump.age"
        archive.chmod(0o600)
        payload = {
            **header,
            "completed_at": datetime.now(UTC).isoformat(),
            "recipient": config["recipient"],
            "sha256": sha256(archive),
            "bytes": archive.stat().st_size,
            "backup_seconds": round(monotonic() - start, 3),
        }
        private_json(
            temporary / "receipt.json",
            {
                "payload": payload,
                "signature": base64.b64encode(key.sign(canonical(payload))).decode(),
            },
        )
        sync_directory(temporary)
        temporary.rename(repository / identifier)
        sync_directory(repository)
        removed = prune(config, key.public_key())
        return {
            "status": "backed_up",
            "backup_id": identifier,
            "pruned": removed,
            "snapshot_at": payload["snapshot_at"],
            "backup_seconds": payload["backup_seconds"],
        }
    finally:
        if timer:
            timer.cancel()
        for process in (dump, encrypt):
            if process and process.poll() is None:
                process.kill()
                process.wait()
        if temporary.exists():
            for name in ("database.dump.age", "receipt.json"):
                (temporary / name).unlink(missing_ok=True)
            temporary.rmdir()


def restore(config, folder, identity, trusted_key):
    start = monotonic()
    public = serialization.load_pem_public_key(protected(trusted_key, secret=False).read_bytes())
    if not isinstance(public, Ed25519PublicKey):
        raise ValueError("Expected an independently trusted Ed25519 public key")
    payload = verified_receipt(folder, public)
    if payload["environment"] != config["environment"]:
        raise ValueError("Backup belongs to a different source environment")
    protected(identity)
    inspect_target(config, restoring=True)
    major = int(query(config, "SELECT current_setting('server_version_num')::int/10000;"))
    if major != payload["postgres_major"]:
        raise ValueError("Restore requires the same PostgreSQL major version")
    if (
        query(
            config,
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema' "
            "AND c.relkind IN ('r','p','v','m','S','f');",
        )
        != "0"
    ):
        raise ValueError("Refusing to overwrite a nonempty restore target")
    # pg_restore inherits the descriptor's offset, not a Python buffered reader's
    # logical position. Keep header parsing and the inherited descriptor aligned.
    with tempfile.TemporaryFile(dir=config["runtime_dir"], buffering=0) as plaintext:
        # Authenticate the complete age stream before pg_restore can change the target.
        with (folder / "database.dump.age").open("rb") as encrypted:
            result = subprocess.run(
                ["age", "--decrypt", "--identity", str(identity)],
                stdin=encrypted,
                stdout=plaintext,
                stderr=subprocess.DEVNULL,
                env=child_env(),
                timeout=config["timeout"],
                check=False,
            )
        if result.returncode:
            raise ValueError("Backup decryption/authentication failed")
        plaintext.seek(0)
        if plaintext.read(len(MAGIC)) != MAGIC:
            raise ValueError("Unexpected backup format")
        size = struct.unpack(">I", plaintext.read(4))[0]
        if size > 8192:
            raise ValueError("Oversized backup metadata")
        header = json.loads(plaintext.read(size))
        if header != {
            k: payload[k]
            for k in (
                "version",
                "environment",
                "backup_id",
                "snapshot_at",
                "revision",
                "postgres_major",
            )
        }:
            raise ValueError("Encrypted metadata differs from its signed receipt")
        offset = plaintext.tell()
        if plaintext.read(5) != b"PGDMP":
            raise ValueError("Expected a PostgreSQL custom archive")
        plaintext.seek(offset)
        result = subprocess.run(
            docker(
                config,
                "pg_restore",
                "--no-password",
                "--single-transaction",
                "--exit-on-error",
                "--no-owner",
                "--role=" + config["role"],
                "-U",
                config["user"],
                "-d",
                config["database"],
            ),
            stdin=plaintext,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=child_env(),
            timeout=config["timeout"],
            check=False,
        )
        if result.returncode:
            raise RuntimeError("Restore did not confirm success; inspect the isolated target")
    revision = query(config, "SELECT version_num FROM migration_meta.alembic_version;")
    if revision != payload["revision"]:
        raise ValueError("Restored migration revision differs")
    return {
        "status": "restored",
        "backup_id": payload["backup_id"],
        "revision": revision,
        "restore_seconds": round(monotonic() - start, 3),
        "recovery_point_age_seconds": round(
            (datetime.now(UTC) - datetime.fromisoformat(payload["snapshot_at"])).total_seconds(), 3
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("backup", "restore", "catalog"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--identity", type=Path)
    parser.add_argument("--trusted-key", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        config = load_config(args.config, source=args.operation != "restore")
        with (Path(config["runtime_dir"]) / "operation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.operation == "backup":
                result = backup(config)
            elif args.operation == "catalog":
                public = signing_key(config).public_key()
                result = {
                    "backups": [
                        verified_receipt(p, public)
                        for p in sorted(Path(config["repository"]).iterdir())
                        if BACKUP_ID.fullmatch(p.name)
                    ]
                }
            else:
                if not all((args.backup, args.identity, args.trusted_key)):
                    parser.error("restore requires --backup, --identity and --trusted-key")
                result = restore(config, args.backup, args.identity, args.trusted_key)
        print(json.dumps(result))
    except Exception:
        parser.exit(1, "Backup operation denied or failed; no credentials are logged\n")


if __name__ == "__main__":
    main()
