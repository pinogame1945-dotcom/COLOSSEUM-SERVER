#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
python3 -m py_compile live_browser.py
python3 test_live_relay.py
/opt/colosseum-browser-lab/venv/bin/python -c 'from playwright.sync_api import BrowserContext; assert callable(BrowserContext.wait_for_event)'
dest=/opt/colosseum-desktop/live_browser.py
[[ -f "$dest" ]]
backup=$(mktemp /root/colosseum-desktop-lifecycle-backup.XXXXXX)
cp "$dest" "$backup"
restore(){
    trap - ERR
    echo "Lifecycle update failed; restoring previous program"
    install -o root -g root -m 0644 "$backup" "$dest"
    systemctl restart colosseum-desktop.service || true
}
trap restore ERR
install -o root -g root -m 0644 live_browser.py "$dest"
systemctl restart colosseum-desktop.service
ip=$(tailscale ip -4 | head -n1)
ok=0
for i in $(seq 1 45); do
    if systemctl is-active --quiet colosseum-desktop.service &&
        printf 'user = "admin:%s"\n' "$(cat /etc/colosseum-engine/password)" | curl --config - --max-time 4 -fsS "http://$ip:8768/api/live" 2>/dev/null | python3 -c 'import json,sys; r=json.load(sys.stdin);assert r["ok"] and "tabs" in r' 2>/dev/null; then
        ok=1;break
    fi
    sleep 1
done
if [[ "$ok" != 1 ]]; then
    journalctl -u colosseum-desktop -n 30 --no-pager || true
    false
fi
trap - ERR
echo "DESKTOP lifecycle update PASS"
echo "Arena UI unchanged. Browser profile retained."
echo "Backup: $backup"
systemctl show colosseum-desktop -p NRestarts -p MainPID -p Result
