#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) == 0 && $(cat /etc/migrationguard/environment) == staging ]]
id mg-tunnel >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin mg-tunnel
install -d -m 0700 -o mg-tunnel -g mg-tunnel /var/lib/migrationguard-webhook
[[ $(sha256sum /usr/local/bin/cloudflared | cut -d' ' -f1) == 55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef ]]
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

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now migrationguard-webhook-ingress.service
