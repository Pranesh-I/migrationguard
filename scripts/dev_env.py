"""Create local Compose settings with unique credentials."""

import argparse
import secrets
from pathlib import Path

PASSWORD_KEYS = {
    "PLATFORM_ADMIN_PASSWORD",
    "PLATFORM_RUNTIME_PASSWORD",
    "PLATFORM_MIGRATION_PASSWORD",
    "DEMO_POSTGRES_PASSWORD",
    "DEMO_COLLECTOR_PASSWORD",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("--port must be between 1024 and 65535")

    root = Path(__file__).resolve().parents[1]
    template = (root / ".env.example").read_text(encoding="utf-8")
    settings = {key: secrets.token_hex(24) for key in PASSWORD_KEYS}
    settings["WEB_PORT"] = str(args.port)
    lines = []
    for line in template.splitlines():
        key, equals, _ = line.partition("=")
        lines.append(f"{key}={settings[key]}" if equals and key in settings else line)

    try:
        with (root / ".env").open("x", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(lines) + "\n")
    except FileExistsError:
        print(".env already exists. Kept the existing local settings.")
    else:
        print("Created .env with unique local credentials.")


if __name__ == "__main__":
    main()
