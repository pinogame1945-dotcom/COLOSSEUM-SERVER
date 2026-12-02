#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
base=/opt/colosseum-browser-lab
"$base/venv/bin/python" -c 'import playwright.sync_api'
ip=$(tailscale ip -4 | head -n1)
python3 -c 'import ipaddress,sys;assert ipaddress.IPv4Address(sys.argv[1]) in ipaddress.IPv4Network("100.64.0.0/10")' "$ip"
python3 -m py_compile browser_engine.py engine_gateway.py
for u in colosseum-engine colosseum-gateway; do
    getent passwd "$u" >/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$u"
done
systemctl stop colosseum-engine-gateway.service colosseum-engine.service 2>/dev/null || true
install -d -m 0755 /opt/colosseum-engine
install -o root -g root -m 0644 browser_engine.py engine_gateway.py /opt/colosseum-engine/
install -d -o root -g root -m 0700 /etc/colosseum-engine
if [[ ! -f /etc/colosseum-engine/password ]]; then
    (umask 077; python3 -c 'import secrets;print(secrets.token_hex(24))' > /etc/colosseum-engine/password)
fi
cat > /etc/systemd/system/colosseum-engine.service <<'EOF'
[Unit]
Description=COLOSSEUM offline browser engine
[Service]
User=colosseum-engine
Group=colosseum-engine
StateDirectory=colosseum-engine
StateDirectoryMode=0700
RuntimeDirectory=colosseum-engine
RuntimeDirectoryMode=0750
Environment=HOME=/var/lib/colosseum-engine
Environment=PLAYWRIGHT_BROWSERS_PATH=/opt/colosseum-browser-lab/browsers
ExecStart=/opt/colosseum-browser-lab/venv/bin/python -B /opt/colosseum-engine/browser_engine.py
Restart=on-failure
RestartSec=3
PrivateNetwork=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=/etc/colosseum-deploy /opt/colosseum-deploy -/var/lib/colosseum-deploy /etc/colosseum-engine
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
MemoryAccounting=yes
CPUAccounting=yes
MemoryMax=6G
TasksMax=512
LimitCORE=0
UMask=0077
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/colosseum-engine-gateway.service <<EOF
[Unit]
Description=COLOSSEUM authenticated browser control gateway
After=tailscaled.service colosseum-engine.service
Wants=tailscaled.service colosseum-engine.service
[Service]
User=colosseum-gateway
Group=colosseum-gateway
SupplementaryGroups=colosseum-engine
LoadCredential=password:/etc/colosseum-engine/password
ExecStart=/usr/bin/python3 -B /opt/colosseum-engine/engine_gateway.py --bind $ip
Restart=on-failure
RestartSec=5
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=/etc/colosseum-deploy /opt/colosseum-deploy -/var/lib/colosseum-deploy -/var/lib/colosseum-engine /etc/colosseum-engine
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
MemoryMax=256M
TasksMax=64
UMask=0077
[Install]
WantedBy=multi-user.target
EOF
ufw allow in on tailscale0 to any port 8767 proto tcp
systemctl daemon-reload
systemctl enable --now colosseum-engine.service colosseum-engine-gateway.service
for i in $(seq 1 30); do
    if [[ -S /run/colosseum-engine/control.sock ]] && [[ $(curl --max-time 2 -s -o /dev/null -w '%{http_code}' "http://$ip:8767/" || true) == 401 ]]; then
        echo "BROWSER ENGINE: http://$ip:8767/"
        echo "Username: admin"
        echo "Password (keep private):"
        cat /etc/colosseum-engine/password
        exit 0
    fi
    sleep 1
done
echo "Engine health check failed; inspect systemctl status colosseum-engine colosseum-engine-gateway"
exit 1
