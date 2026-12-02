#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
base=/opt/colosseum-browser-lab
export PLAYWRIGHT_BROWSERS_PATH="$base/browsers"
chrome=$("$base/venv/bin/python" -c 'from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()')
chrome=$(realpath "$chrome")
[[ "$chrome" == "$base/browsers/"*/chrome && -x "$chrome" ]]
[[ $(stat -c %u "$chrome") == 0 ]]
ip=$(tailscale ip -4 | head -n1)
python3 -c 'import ipaddress,sys;assert ipaddress.IPv4Address(sys.argv[1]) in ipaddress.IPv4Network("100.64.0.0/10")' "$ip"
python3 -m py_compile online_browser.py online_gateway.py
# Ubuntu's user namespace restriction remains globally enabled.
# Attach a userns permission only to the root-owned Chromium executable.
if [[ $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0) == 1 ]]; then
    command -v apparmor_parser >/dev/null
    cat > /etc/apparmor.d/colosseum-chromium <<EOF
abi <abi/4.0>,
include <tunables/global>
profile colosseum-chromium "$chrome" flags=(unconfined) {
  userns,
}
EOF
    apparmor_parser -r /etc/apparmor.d/colosseum-chromium
fi
for u in colosseum-online colosseum-online-gw; do
    getent passwd "$u" >/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$u"
done
systemctl stop colosseum-online-gateway.service colosseum-online.service 2>/dev/null || true
install -d -o root -g root -m 0755 /opt/colosseum-online
install -o root -g root -m 0644 online_browser.py online_gateway.py /opt/colosseum-online/
install -d -o root -g root -m 0700 /etc/colosseum-online
if [[ ! -s /etc/colosseum-online/password ]]; then
    (umask 077; python3 -c 'import secrets; print(secrets.token_hex(24))' > /etc/colosseum-online/password)
fi
cat > /etc/systemd/system/colosseum-online.service <<EOF
[Unit]
Description=COLOSSEUM manual online browser
After=network-online.target
Wants=network-online.target
[Service]
User=colosseum-online
Group=colosseum-online
StateDirectory=colosseum-online
StateDirectoryMode=0700
RuntimeDirectory=colosseum-online
RuntimeDirectoryMode=0750
Environment=HOME=/var/lib/colosseum-online
Environment=PLAYWRIGHT_BROWSERS_PATH=$base/browsers
Environment=CHROMIUM_EXECUTABLE=$chrome
ExecStart=$base/venv/bin/python -B /opt/colosseum-online/online_browser.py
Restart=on-failure
RestartSec=5
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=/etc/colosseum-deploy /etc/colosseum-engine /etc/colosseum-online -/var/lib/colosseum-deploy -/var/lib/colosseum-engine -/var/lib/colosseum-arena -/run/colosseum-engine -/run/tailscale
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
IPAddressDeny=127.0.0.0/8 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 169.254.0.0/16 0.0.0.0/8 224.0.0.0/4 ::1/128 fc00::/7 fe80::/10 ff00::/8 ::ffff:0:0/96
IPAddressAllow=127.0.0.53/32 100.100.100.100/32
MemoryMax=3G
TasksMax=256
LimitCORE=0
UMask=0077
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/colosseum-online-gateway.service <<EOF
[Unit]
Description=COLOSSEUM authenticated manual online browser gateway
After=tailscaled.service colosseum-online.service
Wants=tailscaled.service colosseum-online.service
[Service]
User=colosseum-online-gw
Group=colosseum-online-gw
SupplementaryGroups=colosseum-online
LoadCredential=password:/etc/colosseum-online/password
ExecStart=/usr/bin/python3 -B /opt/colosseum-online/online_gateway.py --bind $ip
Restart=on-failure
RestartSec=5
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=/etc/colosseum-deploy /etc/colosseum-engine /etc/colosseum-online -/var/lib/colosseum-deploy -/var/lib/colosseum-engine -/var/lib/colosseum-arena -/var/lib/colosseum-online -/run/colosseum-engine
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
ufw allow in on tailscale0 to any port 8769 proto tcp
systemctl daemon-reload
systemctl enable --now colosseum-online.service colosseum-online-gateway.service
for i in $(seq 1 30); do
    if [[ -S /run/colosseum-online/control.sock ]] && [[ $(curl --max-time 2 -s -o /dev/null -w '%{http_code}' "http://$ip:8769/" || true) == 401 ]]; then
        echo "ONLINE BROWSER: http://$ip:8769/"
        echo "Username: admin"
        echo "Password (keep private):"
        cat /etc/colosseum-online/password
        exit 0
    fi
    sleep 1
done
echo "Gateway health check failed; inspect systemctl status colosseum-online colosseum-online-gateway"
exit 1
