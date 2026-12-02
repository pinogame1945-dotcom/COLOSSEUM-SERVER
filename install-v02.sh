#!/usr/bin/env bash
# One-time migration from v0.1. Run as root from a reviewed, pinned checkout.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
state=/var/lib/colosseum-deploy
[[ ! -e "$state/current" ]] || { echo "Already migrated; use the deploy UI"; exit 1; }
ip="$(tailscale ip -4)"
sha="$(git rev-parse HEAD)"
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
python3 - "$ip" <<'PY'
import ipaddress,sys
assert ipaddress.IPv4Address(sys.argv[1]) in ipaddress.IPv4Network("100.64.0.0/10")
PY
ip -4 addr show dev tailscale0 | grep -Fq " $ip/"
python3 -m py_compile manager.py deploy.py
systemctl is-active --quiet colosseum-manager.service
test -f /etc/systemd/system/colosseum-manager.service
cp -a /etc/systemd/system/colosseum-manager.service /etc/systemd/system/colosseum-manager.v01-backup
getent passwd colosseum-deploy >/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin colosseum-deploy
install -d -o colosseum-deploy -g colosseum-deploy -m 0755 "$state" "$state/releases" "$state/releases/$sha"
install -o colosseum-deploy -g colosseum-deploy -m 0644 manager.py "$state/releases/$sha/manager.py"
ln -s "releases/$sha" "$state/current"
install -o colosseum-deploy -g colosseum-deploy -m 0600 /dev/null "$state/restart"
install -d -m 0755 /opt/colosseum-deploy
install -o root -g root -m 0644 deploy.py /opt/colosseum-deploy/deploy.py
install -d -m 0700 /etc/colosseum-deploy
if [[ ! -f /etc/colosseum-deploy/password ]]; then
    (umask 077; python3 -c 'import secrets; print(secrets.token_hex(24))' > /etc/colosseum-deploy/password)
fi
restore() {
    rc=$?
    trap - EXIT
    if (( rc != 0 )); then
        echo "Migration failed. Restoring v0.1 manager."
        systemctl disable --now colosseum-deploy.service colosseum-reload.path 2>/dev/null || true
        systemctl stop colosseum-reload.service 2>/dev/null || true
        cp -a /etc/systemd/system/colosseum-manager.v01-backup /etc/systemd/system/colosseum-manager.service
        systemctl daemon-reload
        systemctl restart colosseum-manager.service || true
        rm -f "$state/current"
    fi
    exit "$rc"
}
trap restore EXIT
cat > /etc/systemd/system/colosseum-manager.service <<EOF
[Unit]
Description=COLOSSEUM MANAGER
After=network-online.target tailscaled.service
Wants=network-online.target
Requires=tailscaled.service

[Service]
DynamicUser=yes
ExecStart=/usr/bin/python3 -B $state/current/manager.py --bind $ip --port 8765
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
InaccessiblePaths=/etc/colosseum-deploy /opt/colosseum-deploy
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_UNIX
UMask=0077
MemoryMax=512M
TasksMax=64

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/colosseum-reload.path <<EOF
[Unit]
Description=Watch fixed manager restart request

[Path]
PathChanged=$state/restart
Unit=colosseum-reload.service

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/colosseum-reload.service <<'EOF'
[Unit]
Description=Restart only the unprivileged COLOSSEUM manager
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl restart colosseum-manager.service
EOF
cat > /etc/systemd/system/colosseum-deploy.service <<EOF
[Unit]
Description=COLOSSEUM deployment controller
After=network-online.target tailscaled.service colosseum-reload.path colosseum-manager.service
Wants=network-online.target colosseum-reload.path
Requires=tailscaled.service

[Service]
User=colosseum-deploy
Group=colosseum-deploy
ExecStart=/usr/bin/python3 -B /opt/colosseum-deploy/deploy.py --bind $ip
LoadCredential=password:/etc/colosseum-deploy/password
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ReadWritePaths=$state
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
UMask=0077
MemoryMax=512M
TasksMax=64

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
ufw allow in on tailscale0 to any port 8766 proto tcp
systemctl enable --now colosseum-reload.path
systemctl restart colosseum-manager.service
curl --noproxy '*' --fail --silent --show-error --retry 15 --retry-connrefused --retry-delay 1 "http://$ip:8765/api/status" | jq -e --arg sha "$sha" '.release == $sha'
systemctl enable --now colosseum-deploy.service
# Confirm updater listens and challenges an unauthenticated request.
for i in $(seq 1 15); do
    code="$(curl --noproxy '*' --max-time 2 -s -o /dev/null -w '%{http_code}' "http://$ip:8766/" || true)"
    [[ "$code" == 401 ]] && break
    sleep 1
done
[[ "$code" == 401 ]]
trap - EXIT
echo "MANAGER: http://$ip:8765/"
echo "DEPLOY:  http://$ip:8766/"
echo "DEPLOY USER: admin"
echo "DEPLOY PASSWORD (save privately; do not share):"
cat /etc/colosseum-deploy/password
