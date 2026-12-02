#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
python3 -m py_compile arena.py live_browser.py
bash -n desktop-session-live.sh
python3 test_live_relay.py
[[ -x /opt/colosseum-browser-lab/venv/bin/python ]]
[[ -f /opt/colosseum-desktop/desktop-session.sh && -f /opt/colosseum-arena/arena.py ]]
[[ -f /etc/systemd/system/colosseum-desktop.service.d/60-clipboard.conf && -f /etc/systemd/system/colosseum-arena.service.d/60-clipboard.conf ]]
[[ -d /run/colosseum-bridge ]]
backup=$(mktemp -d /root/colosseum-live-backup.XXXXXX)
cp /opt/colosseum-arena/arena.py "$backup/arena.py"
cp /opt/colosseum-desktop/desktop-session.sh "$backup/desktop-session.sh"
restore(){
    trap - ERR
    echo "Live upgrade failed; restoring existing program"
    install -m 0644 "$backup/arena.py" /opt/colosseum-arena/arena.py
    install -m 0755 "$backup/desktop-session.sh" /opt/colosseum-desktop/desktop-session.sh
    systemctl restart colosseum-desktop.service colosseum-arena.service || true
}
trap restore ERR
install -o root -g root -m 0644 live_browser.py live_adapters.js /opt/colosseum-desktop/
install -o root -g root -m 0644 arena.py /opt/colosseum-arena/arena.py
install -o root -g root -m 0755 desktop-session-live.sh /opt/colosseum-desktop/desktop-session.sh
systemctl restart colosseum-desktop.service colosseum-arena.service
ip=$(tailscale ip -4 | head -n1)
ok=0
for i in $(seq 1 30); do
    if printf 'user = "admin:%s"\n' "$(cat /etc/colosseum-engine/password)" | curl --config - --max-time 4 -fsS "http://$ip:8768/api/live" | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["ok"] and "tabs" in r and "jobs" in r' 2>/dev/null; then
        ok=1;break
    fi
    sleep 1
done
[[ "$ok" == 1 ]]
trap - ERR
echo "LIVE ARENA: http://$ip:8768/live"
echo "Browser sandbox and authenticated relay health check PASS"
echo "Existing Chromium profile retained; actual service login and first turn require verification"
echo "Backup: $backup"
