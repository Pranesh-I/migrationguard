#!/usr/bin/env bash
set -euo pipefail
role=${1:?platform or runner}
environment=${2:?staging or production}
[[ "$role" == platform || "$role" == runner ]]
[[ "$environment" == staging || "$environment" == production ]]
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
if [[ "$role" == platform ]]; then
    [[ $(id -u) == 0 ]]
    [[ $(cat /etc/migrationguard/environment) == "$environment" ]]
    install -m 0755 -d /usr/local/lib/migrationguard
    install -m 0755 "$source_dir/monitor-host.py" /usr/local/lib/migrationguard/monitor-host.py
    command="/usr/bin/python3 /usr/local/lib/migrationguard/monitor-host.py --role platform --environment $environment --project mg-$environment --origin https://$environment.migrationguard.test --certificate /etc/migrationguard/tls/server.crt"
    units=/etc/systemd/system
    control=(systemctl)
    install -d -m 0755 /etc/systemd/journald.conf.d
    printf '[Journal]\nSystemMaxUse=100M\nRuntimeMaxUse=50M\nMaxRetentionSec=7day\n' \
        >/etc/systemd/journald.conf.d/60-migrationguard.conf
    systemctl restart systemd-journald.service
else
    [[ $(id -u) != 0 ]]
    command="/usr/bin/python3 %h/migrationguard/infra/deploy/monitor-host.py --role runner --environment $environment"
    units="$HOME/.config/systemd/user"
    mkdir -p "$units"
    control=(systemctl --user)
fi
cat >"$units/migrationguard-monitor.service" <<EOF
[Unit]
Description=MigrationGuard bounded host health checks
After=network-online.target

[Service]
Type=oneshot
Environment=DOCKER_HOST=unix://%t/docker.sock
ExecStart=$command
TimeoutStartSec=45
NoNewPrivileges=yes
UMask=0077
EOF
# Platform uses its system Docker socket; runners use their user runtime socket.
if [[ "$role" == platform ]]; then
    sed -i '/^Environment=DOCKER_HOST=/d' "$units/migrationguard-monitor.service"
fi
cat >"$units/migrationguard-monitor.timer" <<'EOF'
[Unit]
Description=Check MigrationGuard health every minute

[Timer]
OnBootSec=2min
OnUnitActiveSec=1min
AccuracySec=10s
Unit=migrationguard-monitor.service

[Install]
WantedBy=timers.target
EOF
"${control[@]}" daemon-reload
"${control[@]}" enable --now migrationguard-monitor.timer
"${control[@]}" start migrationguard-monitor.service
