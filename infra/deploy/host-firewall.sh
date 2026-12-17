#!/usr/bin/env bash
set -euo pipefail
role=${1:?platform or runner}
management=${2:?management IPv4 address}
peer=${3:?platform or runner IPv4 address}
[[ $(id -u) == 0 ]]
[[ "$role" == platform || "$role" == runner ]]
# Values must be single IPv4 addresses, never shell/firewall expressions.
python3 -c 'import ipaddress,sys; [ipaddress.IPv4Address(v) for v in sys.argv[1:]]' \
    "$management" "$peer"
if [[ "${4:-}" != --restore ]]; then
    ufw default deny incoming
    ufw default allow outgoing
    ufw allow from "$management" to any port 22 proto tcp
fi
if [[ "$role" == platform ]]; then
    if [[ "${4:-}" != --restore ]]; then
        ufw allow from "$management" to any port 443 proto tcp
        ufw allow from "$peer" to any port 443 proto tcp
        ufw allow from "$management" to any port 80 proto tcp
    fi
    # Published Docker traffic traverses DOCKER-USER, rather than UFW INPUT.
    interface=$(ip -o route show default | awk '{print $5; exit}')
    iptables -N MIGRATIONGUARD-EDGE 2>/dev/null || true
    iptables -F MIGRATIONGUARD-EDGE
    iptables -A MIGRATIONGUARD-EDGE -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
    for source in "$management" "$peer"; do
        iptables -A MIGRATIONGUARD-EDGE -s "$source" -p tcp \
            -m multiport --dports 80,443 -j ACCEPT
    done
    iptables -A MIGRATIONGUARD-EDGE -j DROP
    iptables -C DOCKER-USER -i "$interface" -j MIGRATIONGUARD-EDGE 2>/dev/null || \
        iptables -I DOCKER-USER 1 -i "$interface" -j MIGRATIONGUARD-EDGE
else
    for port in 22 5432 6379 2375 2376; do
        ufw deny out to any port "$port" proto tcp
    done
    ufw allow out to "$peer" port 443 proto tcp
    for network in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16; do
        ufw deny out to "$network" port 443 proto tcp
    done
fi
if [[ "${4:-}" != --restore ]]; then ufw --force enable; fi
if [[ "$role" == platform && "${4:-}" != --restore ]]; then
    # Docker recreates its chains on restart; replay the reviewed ingress policy.
    install -m 0700 "$0" /usr/local/sbin/migrationguard-host-firewall
    cat >/etc/systemd/system/migrationguard-edge.service <<EOF
[Unit]
Description=MigrationGuard published-port ingress policy
Requires=docker.service
After=docker.service ufw.service
PartOf=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/migrationguard-host-firewall platform $management $peer --restore

[Install]
WantedBy=multi-user.target docker.service
EOF
    systemctl daemon-reload
    systemctl enable --now migrationguard-edge.service
fi
