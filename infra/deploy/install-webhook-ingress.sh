#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) == 0 && $(cat /etc/migrationguard/environment) == staging ]]
command -v pgrep >/dev/null
[[ $(sha256sum /usr/local/bin/cloudflared | cut -d' ' -f1) == 55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef ]]
# Reserve a host-only identity independently of automatically allocated container IDs.
tunnel_uid=18061
tunnel_gid=18061
uid_owner=$(getent passwd "$tunnel_uid" | cut -d: -f1 || true)
gid_owner=$(getent group "$tunnel_gid" | cut -d: -f1 || true)
[[ -z "$uid_owner" || "$uid_owner" == mg-tunnel ]]
[[ -z "$gid_owner" || "$gid_owner" == mg-tunnel ]]
state_directory=/var/lib/migrationguard-webhook
[[ ! -L "$state_directory" ]]
if id mg-tunnel >/dev/null 2>&1; then
    [[ $(id -gn mg-tunnel) == mg-tunnel ]]
    old_uid=$(id -u mg-tunnel)
    old_gid=$(id -g mg-tunnel)
    if [[ "$old_uid" != "$tunnel_uid" || "$old_gid" != "$tunnel_gid" ]]; then
        # The operator must quiesce services sharing the legacy numeric identity first.
        systemctl stop migrationguard-webhook-ingress.service
        if pgrep -u "$old_uid" >/dev/null; then
            echo 'Legacy tunnel UID still has running processes; stop the affected staging services first.' >&2
            exit 1
        fi
        [[ $(getent passwd | awk -F: -v gid="$old_gid" '$4 == gid && $1 != "mg-tunnel" {print $1}') == '' ]]
        if [[ "$old_gid" != "$tunnel_gid" ]]; then
            groupmod --gid "$tunnel_gid" mg-tunnel
        fi
        usermod --uid "$tunnel_uid" --gid "$tunnel_gid" --shell /usr/sbin/nologin mg-tunnel
        if [[ -d "$state_directory" ]]; then
            find "$state_directory" -xdev -uid "$old_uid" -exec chown -h mg-tunnel:mg-tunnel {} +
        fi
    fi
else
    if [[ -z "$gid_owner" ]]; then
        groupadd --system --gid "$tunnel_gid" mg-tunnel
    fi
    useradd --system --uid "$tunnel_uid" --gid "$tunnel_gid" --no-create-home \
        --shell /usr/sbin/nologin mg-tunnel
fi
[[ $(id -u mg-tunnel) == "$tunnel_uid" && $(id -g mg-tunnel) == "$tunnel_gid" ]]
install -d -m 0700 -o mg-tunnel -g mg-tunnel "$state_directory"
chmod 755 /usr/local/bin/cloudflared
cat >/etc/systemd/system/migrationguard-webhook-ingress.service <<'EOF'
[Unit]
Description=MigrationGuard staging webhook-only public ingress
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=/opt/migrationguard/.venv/bin/python /opt/migrationguard/infra/deploy/webhook-ingress.py
Restart=always
RestartSec=15
TimeoutStopSec=15
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectProc=invisible
CapabilityBoundingSet=~CAP_SYS_PTRACE

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable migrationguard-webhook-ingress.service
systemctl restart migrationguard-webhook-ingress.service
