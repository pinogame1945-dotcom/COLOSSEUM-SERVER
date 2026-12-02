#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
ip=$(tailscale ip -4 | head -n1)
python3 -c 'import ipaddress,sys;assert ipaddress.IPv4Address(sys.argv[1]) in ipaddress.IPv4Network("100.64.0.0/10")' "$ip"
python3 -m py_compile arena.py
[[ -s /etc/colosseum-engine/password ]]
getent passwd colosseum-arena >/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin colosseum-arena
install -d -o root -g root -m 0755 /opt/colosseum-arena
install -o root -g root -m 0644 arena.py /opt/colosseum-arena/arena.py
cat > /etc/systemd/system/colosseum-arena.service <<EOF
[Unit]
Description=COLOSSEUM ARENA simulation service
After=tailscaled.service
Wants=tailscaled.service
[Service]
User=colosseum-arena
Group=colosseum-arena
StateDirectory=colosseum-arena
StateDirectoryMode=0700
LoadCredential=password:/etc/colosseum-engine/password
ExecStart=/usr/bin/python3 -B /opt/colosseum-arena/arena.py --bind $ip
Restart=on-failure
RestartSec=5
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=/etc/colosseum-deploy /opt/colosseum-deploy -/var/lib/colosseum-deploy /etc/colosseum-engine -/var/lib/colosseum-engine
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
IPAddressDeny=any
IPAddressAllow=100.64.0.0/10
MemoryMax=256M
TasksMax=64
UMask=0077
[Install]
WantedBy=multi-user.target
EOF
ufw allow in on tailscale0 to any port 8768 proto tcp
systemctl daemon-reload
systemctl enable colosseum-arena.service
systemctl restart colosseum-arena.service
for i in $(seq 1 30); do
    if [[ $(curl --max-time 2 -s -o /dev/null -w '%{http_code}' "http://$ip:8768/" || true) == 401 ]]; then
        echo "ARENA: http://$ip:8768/"
        echo "Use existing BROWSER ENGINE admin credential."
        exit 0
    fi
    sleep 1
done
echo "Arena health check failed; inspect systemctl status colosseum-arena"
exit 1
