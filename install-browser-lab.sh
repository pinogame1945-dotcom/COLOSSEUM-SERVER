#!/usr/bin/env bash
# One-time browser lab install. Run as root from a reviewed, pinned checkout.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
if systemctl is-active --quiet colosseum-browser-lab.service; then
    echo "Browser lab already running"; exit 1
fi
python3 -m py_compile browser_lab.py
getent passwd colosseum-lab >/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin colosseum-lab
base=/opt/colosseum-browser-lab
install -d -o root -g root -m 0755 "$base" "$base/browsers"
python3 -m venv "$base/venv"
"$base/venv/bin/python" -m pip install --disable-pip-version-check playwright==1.65.3
export PLAYWRIGHT_BROWSERS_PATH="$base/browsers"
"$base/venv/bin/python" -m playwright install --with-deps chromium
chmod -R a+rX "$base/browsers"
install -o root -g root -m 0644 browser_lab.py "$base/browser_lab.py"
install -d -o colosseum-lab -g colosseum-lab -m 0755 /var/lib/colosseum-browser-lab
cat > /etc/systemd/system/colosseum-browser-lab.service <<'EOF'
[Unit]
Description=COLOSSEUM offline browser benchmark

[Service]
Type=oneshot
User=colosseum-lab
Group=colosseum-lab
StateDirectory=colosseum-browser-lab
StateDirectoryMode=0755
Environment=HOME=/var/lib/colosseum-browser-lab
Environment=PLAYWRIGHT_BROWSERS_PATH=/opt/colosseum-browser-lab/browsers
ExecStart=/opt/colosseum-browser-lab/venv/bin/python -B /opt/colosseum-browser-lab/browser_lab.py
ExecStopPost=/opt/colosseum-browser-lab/venv/bin/python -B /opt/colosseum-browser-lab/browser_lab.py --finalize
TimeoutStartSec=300
LimitCORE=0
PrivateNetwork=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=/etc/colosseum-deploy /opt/colosseum-deploy -/var/lib/colosseum-deploy
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
MemoryAccounting=yes
CPUAccounting=yes
MemoryMax=6G
TasksMax=512
UMask=0077
EOF
systemctl daemon-reload
# Start a bounded, one-shot test. No new firewall rules or public listener.
systemctl start --no-block colosseum-browser-lab.service
echo "Browser lab started. Report: /var/lib/colosseum-browser-lab/report.json"
echo "To check: systemctl status colosseum-browser-lab.service --no-pager"
echo "To rerun after completion: systemctl start --no-block colosseum-browser-lab.service"
