#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) == 0 && ${1:-} == delivery && ${2:-} == management ]]
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl git openssh-client python3 python3-venv \
    open-vm-tools ufw libicu74 libssl3t64 zlib1g libkrb5-3 liblttng-ust1t64
id mg-actions >/dev/null 2>&1 || useradd --create-home --shell /bin/bash mg-actions
install -d -m 0755 /etc/migrationguard
printf 'delivery\n' >/etc/migrationguard/role
printf 'management\n' >/etc/migrationguard/environment
cat >/etc/ssh/sshd_config.d/60-migrationguard.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
install -d -m 0755 /run/sshd
sshd -t
systemctl restart ssh.service
systemctl enable --now open-vm-tools.service
ufw default deny incoming
ufw default allow outgoing
ufw allow from 192.168.112.1 to any port 22 proto tcp
for peer in 192.168.112.10 192.168.112.11; do
    ufw allow out to "$peer" port 22 proto tcp
done
for port in 22 5432 6379 2375 2376; do ufw deny out to any port "$port" proto tcp; done
ufw --force enable
touch /var/lib/migrationguard-host-ready
