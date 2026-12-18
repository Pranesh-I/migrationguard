#!/usr/bin/env bash
set -euo pipefail
environment=${1:?staging or production}
shift
[[ "$environment" == staging || "$environment" == production ]]
[[ $(id -u) == 0 && $(cat /etc/migrationguard/environment) == "$environment" ]]
secrets=/etc/migrationguard/secrets/platform.env
[[ -f "$secrets" && ! -L "$secrets" && $(stat -c '%a' "$secrets") == 600 ]]
repo=$(cd -- "$(dirname -- "$0")/../.." && pwd)
cd -- "$repo"
delivery=()
if [[ -f /etc/migrationguard/current-release.env ]]; then
    delivery=(--env-file /etc/migrationguard/current-release.env -f infra/deploy/compose.delivery.yaml)
    if [[ "$environment" == staging ]]; then
        delivery+=(--profile github)
    fi
fi
exec docker compose --env-file "$secrets" -p "mg-$environment" \
    -f compose.yaml -f infra/deploy/compose.host.yaml \
    -f infra/deploy/compose.broker.yaml -f compose.github.yaml \
    -f infra/deploy/compose.ops.yaml "${delivery[@]}" "$@"
