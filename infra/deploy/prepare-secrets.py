"""Prepare private per-environment runtime files without printing their values."""

import argparse
import json
import os
import re
import tempfile
from pathlib import Path
from secrets import token_hex

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key


def read_env(path):
    values = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, equals, value = line.partition("=")
        if not equals or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key in values:
            raise ValueError("Invalid or duplicate environment key")
        if any(char in value for char in "\r\n\x00"):
            raise ValueError("Invalid environment value")
        values[key] = value
    return values


def private_write(path, value, *, uid=0, gid=0):
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file():
            raise ValueError("Secret destination must be a regular file")
        metadata = path.stat()
        if (path.read_text() == value and metadata.st_uid == uid and metadata.st_gid == gid
                and metadata.st_mode & 0o777 == 0o600):
            return
    descriptor, temporary = tempfile.mkstemp(prefix=".prepare-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(value)
        os.chown(temporary, uid, gid)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prepare(environment, source, github_input, output, *, application_uid=10001):
    repo = Path(__file__).resolve().parents[2]
    if output == repo or repo in output.parents:
        raise ValueError("Runtime secrets must stay outside the checkout")
    if not 100 <= application_uid <= 65535:
        raise ValueError("Expected an unprivileged application UID")
    if github_input is not None and (github_input.is_symlink() or not github_input.is_file()):
        raise ValueError("GitHub input must be a private regular file")
    if github_input is not None and github_input.stat().st_mode & 0o077:
        raise ValueError("GitHub input permissions are too broad")
    github = json.loads(github_input.read_text()) if github_input is not None else None
    if github is not None:
        key = load_pem_private_key(github["private_key"].encode(), password=None)
        if (not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048
                or github["environment"] != environment):
            raise ValueError("GitHub identity does not match this environment")
        if not isinstance(github["app_id"], int) or github["app_id"] <= 0:
            raise ValueError("Expected a GitHub App ID")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", github["webhook_secret"]):
            raise ValueError("Expected a strong webhook secret")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    if output.is_symlink() or output.stat().st_uid != 0 or output.stat().st_mode & 0o077:
        raise ValueError("Runtime secret directory must be private and root-owned")
    destination = output / "platform.env"
    values = read_env(destination if destination.exists() else source)
    expected_host = f"{environment}.migrationguard.test"
    if values.get("PLATFORM_HOST") != expected_host:
        raise ValueError("Existing platform configuration belongs to another environment")
    for name in ("PLATFORM_ADMIN_PASSWORD", "PLATFORM_RUNTIME_PASSWORD",
                 "PLATFORM_MIGRATION_PASSWORD"):
        if not re.fullmatch(r"[a-f0-9]{48,128}", values.get(name, "")):
            raise ValueError("Expected existing generated database credentials")
    passwords = [values[name] for name in ("PLATFORM_ADMIN_PASSWORD",
                                          "PLATFORM_RUNTIME_PASSWORD",
                                          "PLATFORM_MIGRATION_PASSWORD")]
    if len(set(passwords)) != 3:
        raise ValueError("Database roles must have independent credentials")
    password = values.get("REDIS_PASSWORD") or token_hex(32)
    if not re.fullmatch(r"[a-f0-9]{64}", password):
        raise ValueError("Expected a generated Redis credential")
    values.update(
        REDIS_PASSWORD=password, CELERY_BROKER_URL=f"redis://:{password}@redis:6379/0",
        APP_ORIGIN=f"https://{expected_host}",
        REDIS_CONFIG_SOURCE=str(output / "redis.conf"),
        GITHUB_INSTALLATION_ORGANIZATIONS=values.get("GITHUB_INSTALLATION_ORGANIZATIONS") or "{}",
    )
    if github is not None:
        values.update(GITHUB_APP_ID=str(github["app_id"]),
                      GITHUB_WEBHOOK_SECRET=github["webhook_secret"],
                      GITHUB_PRIVATE_KEY_SOURCE=str(output / "github-app.pem"))
        private_write(output / "github-app.pem", github["private_key"],
                      uid=application_uid, gid=application_uid)
    private_write(output / "redis.conf", "bind 0.0.0.0\nprotected-mode yes\nport 6379\n"
                  f"requirepass {password}\nsave \"\"\nappendonly no\n", uid=999, gid=999)
    content = "\n".join(f"{name}={value}" for name, value in values.items()) + "\n"
    private_write(destination, content)
    return {"environment": environment, "github_app_id": int(values.get("GITHUB_APP_ID") or 0),
            "database_roles": 3, "redis_authentication": True,
            "github_configured": bool(values.get("GITHUB_APP_ID"))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=("staging", "production"), required=True)
    parser.add_argument("--existing-env", type=Path, required=True)
    parser.add_argument("--github-input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--application-uid", type=int, required=True)
    args = parser.parse_args()
    if os.name != "posix" or os.geteuid() != 0:
        parser.error("Run as the platform VM administrator")
    if Path("/etc/migrationguard/environment").read_text().strip() != args.environment:
        parser.error("Host environment does not match")
    try:
        print(json.dumps(prepare(args.environment, args.existing_env,
                                 args.github_input, args.output.resolve(),
                                 application_uid=args.application_uid)))
    except (ValueError, KeyError, TypeError, OSError):
        parser.exit(1, "Secret preparation failed; inspect private inputs without logging values\n")


if __name__ == "__main__":
    main()
