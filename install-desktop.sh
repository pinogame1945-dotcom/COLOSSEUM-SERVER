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
python3 -c 'import ipaddress,sys; assert ipaddress.IPv4Address(sys.argv[1]) in ipaddress.IPv4Network("100.64.0.0/10")' "$ip"
[[ -s /etc/colosseum-online/password ]]
bash -n desktop-session.sh
python3 -m py_compile desktop_auth.py
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    tigervnc-standalone-server tigervnc-tools novnc websockify openbox \
    xauth x11-xserver-utils fonts-noto-cjk
help=$(websockify --help 2>&1)
for opt in --unix-target --web-auth --auth-plugin; do
    grep -q -- "$opt" <<< "$help" || { echo "Unsupported websockify option: $opt" >&2; exit 1; }
done
# Ubuntu 24.04 ships websockify 0.10.0, without --file-only.
# The authenticated web root contains only the packaged noVNC assets.
file_only=""
if grep -q -- --file-only <<< "$help"; then file_only=--file-only; fi
[[ -f /usr/share/novnc/vnc.html ]]
if [[ $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0) == 1 ]]; then
    [[ -f /etc/apparmor.d/colosseum-chromium ]]
    apparmor_parser -r /etc/apparmor.d/colosseum-chromium
fi
for u in colosseum-desktop colosseum-desktop-gw; do
    getent passwd "$u" >/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$u"
done
systemctl stop colosseum-desktop-gateway.service colosseum-desktop.service 2>/dev/null || true
install -d -o root -g root -m 0755 /opt/colosseum-desktop
install -o root -g root -m 0755 desktop-session.sh /opt/colosseum-desktop/
install -o root -g root -m 0644 desktop_auth.py /opt/colosseum-desktop/
install -d -o root -g root -m 0700 /etc/colosseum-desktop
if [[ ! -s /etc/colosseum-desktop/vnc-secret ]]; then
    (umask 077; python3 -c 'import secrets,string;print("".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(8)))' > /etc/colosseum-desktop/vnc-secret)
fi
(umask 077; tigervncpasswd -f < /etc/colosseum-desktop/vnc-secret > /etc/colosseum-desktop/vncpasswd)
cat > /etc/systemd/system/colosseum-desktop.service <<EOF
[Unit]
Description=COLOSSEUM private manual desktop
After=network-online.target
Wants=network-online.target
[Service]
User=colosseum-desktop
Group=colosseum-desktop
StateDirectory=colosseum-desktop
StateDirectoryMode=0700
RuntimeDirectory=colosseum-desktop
RuntimeDirectoryMode=0750
Environment=HOME=/var/lib/colosseum-desktop
Environment=CHROMIUM_EXECUTABLE=$chrome
LoadCredential=vncpasswd:/etc/colosseum-desktop/vncpasswd
ExecStart=/opt/colosseum-desktop/desktop-session.sh
Restart=on-failure
RestartSec=5
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=/etc/colosseum-deploy /etc/colosseum-engine /etc/colosseum-online /etc/colosseum-desktop -/var/lib/colosseum-deploy -/var/lib/colosseum-engine -/var/lib/colosseum-arena -/var/lib/colosseum-online -/run/colosseum-engine -/run/colosseum-online -/run/tailscale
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
cat > /etc/systemd/system/colosseum-desktop-gateway.service <<EOF
[Unit]
Description=COLOSSEUM authenticated noVNC gateway
After=tailscaled.service colosseum-desktop.service
Wants=tailscaled.service colosseum-desktop.service
[Service]
User=colosseum-desktop-gw
Group=colosseum-desktop-gw
SupplementaryGroups=colosseum-desktop
LoadCredential=password:/etc/colosseum-online/password
Environment=PYTHONPATH=/opt/colosseum-desktop
ExecStart=/usr/bin/websockify --web=/usr/share/novnc --web-auth $file_only --auth-plugin=desktop_auth.TailnetAuth --auth-source=$ip:8770 --unix-target=/run/colosseum-desktop/rfb.sock $ip:8770
Restart=on-failure
RestartSec=5
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=/etc/colosseum-deploy /etc/colosseum-engine /etc/colosseum-online /etc/colosseum-desktop -/var/lib/colosseum-deploy -/var/lib/colosseum-engine -/var/lib/colosseum-arena -/var/lib/colosseum-online -/var/lib/colosseum-desktop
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
systemctl daemon-reload
systemctl start colosseum-desktop.service colosseum-desktop-gateway.service
url="http://$ip:8770/vnc.html"
ok=0
for i in $(seq 1 30); do
    if [[ -S /run/colosseum-desktop/rfb.sock ]] && [[ $(curl --max-time 2 -s -o /dev/null -w '%{http_code}' "$url" || true) == 401 ]]; then
        if printf 'user = "admin:%s"\n' "$(cat /etc/colosseum-online/password)" | curl --config - --max-time 3 -fsS "$url" >/dev/null; then
            ok=1
            break
        fi
    fi
    sleep 1
done
if [[ $ok != 1 ]]; then
    systemctl stop colosseum-desktop-gateway.service colosseum-desktop.service
    echo "Desktop health check failed; inspect journalctl -u colosseum-desktop -u colosseum-desktop-gateway -n 60 --no-pager"
    exit 1
fi
ufw allow in on tailscale0 to any port 8770 proto tcp
systemctl enable colosseum-desktop.service colosseum-desktop-gateway.service
echo "DESKTOP: $url"
echo "Web login: admin / existing ONLINE BROWSER password"
echo "VNC password (keep private):"
cat /etc/colosseum-desktop/vnc-secret
echo "First verify chrome://sandbox/ before manual navigation."
