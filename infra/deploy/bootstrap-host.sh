#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
role=${1:?platform or runner}
environment=${2:?staging or production}
[[ "$role" == platform || "$role" == runner ]]
[[ "$environment" == staging || "$environment" == production ]]
for item in role environment; do
    if [[ -f "/etc/migrationguard/$item" && "$(cat "/etc/migrationguard/$item")" != "${!item}" ]]; then
        echo "Existing host identity does not match requested role/environment" >&2
        exit 1
    fi
done

apt-get update
apt-get install -y ca-certificates curl uidmap dbus-user-session apparmor git \
    python3-venv open-vm-tools ufw
install -m 0755 -d /etc/apt/keyrings /etc/migrationguard
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
cat >/etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $VERSION_CODENAME
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-ce-rootless-extras \
    docker-buildx-plugin docker-compose-plugin
printf '%s\n' "$environment" >/etc/migrationguard/environment
printf '%s\n' "$role" >/etc/migrationguard/role

# SSH keys are injected separately by cloud-init; password/root login stays disabled.
cat >/etc/ssh/sshd_config.d/60-migrationguard.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
sshd -t
systemctl restart ssh.service
systemctl enable --now open-vm-tools.service

if [[ "$role" == runner ]]; then
    systemctl disable --now docker.service docker.socket
    systemctl mask docker.service docker.socket
    id mg-runner >/dev/null 2>&1 || adduser --disabled-password --gecos '' mg-runner
    install -m 0700 -o mg-runner -g mg-runner -d /home/mg-runner/.ssh
    install -m 0600 -o mg-runner -g mg-runner \
        /etc/migrationguard/runner.pub /home/mg-runner/.ssh/authorized_keys
    runner_uid=$(id -u mg-runner)
    install -d "/etc/systemd/system/user@${runner_uid}.service.d"
    printf '[Service]\nDelegate=cpu cpuset io memory pids\n' \
        >"/etc/systemd/system/user@${runner_uid}.service.d/migrationguard.conf"
    systemctl daemon-reload
    loginctl enable-linger mg-runner
    systemctl start "user@${runner_uid}.service"
    runner_env=(env "XDG_RUNTIME_DIR=/run/user/${runner_uid}" \
        "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/${runner_uid}/bus")
    if ! runuser -u mg-runner -- "${runner_env[@]}" docker info >/dev/null 2>&1; then
        runuser -u mg-runner -- "${runner_env[@]}" dockerd-rootless-setuptool.sh install
    fi
    runuser -u mg-runner -- "${runner_env[@]}" systemctl --user enable --now docker.service
else
    systemctl enable --now docker.service
fi
touch /var/lib/migrationguard-host-ready
