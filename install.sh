#!/usr/bin/env bash
# Initial installation only. Run as root from a reviewed checkout.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root or with sudo"; exit 1; }
cd -- "$(dirname -- "$0")"
ip="$(tailscale ip -4)"
python3 - "$ip" <<'PY'
import ipaddress, sys
if ipaddress.IPv4Address(sys.argv[1]) not in ipaddress.IPv4Network("100.64.0.0/10"):
    raise SystemExit("Invalid Tailscale IPv4")
PY
ip -4 addr show dev tailscale0 | grep -Fq " $ip/" || { echo "Tailscale address is not assigned"; exit 1; }
python3 -m py_compile manager.py
install -d -m 0755 /opt/colosseum-manager
install -o root -g root -m 0644 manager.py /opt/colosseum-manager/manager.py
cat > /etc/systemd/system/colosseum-manager.service <<EOF
[Unit]
Description=COLOSSEUM MANAGER
After=network-online.target tailscaled.service
Wants=network-online.target
Requires=tailscaled.service

[Service]
Type=simple
DynamicUser=yes
WorkingDirectory=/opt/colosseum-manager
ExecStart=/usr/bin/python3 -B /opt/colosseum-manager/manager.py --bind $ip --port 8765
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_UNIX
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
ufw allow in on tailscale0 to any port 8765 proto tcp
systemctl enable colosseum-manager.service
systemctl restart colosseum-manager.service
curl --noproxy '*' --fail --silent --show-error --retry 10 --retry-connrefused --retry-delay 1 "http://$ip:8765/health"
echo "Open on your Tailscale-connected smartphone: http://$ip:8765/"
echo "Service: colosseum-manager.service"
