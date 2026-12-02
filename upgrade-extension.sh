#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
python3 -m py_compile extension_bridge.py arena.py
python3 extension_bridge.py --test
bash -n desktop-session-extension.sh
if command -v node >/dev/null; then node --check extension/popup.js; node --check extension/adapter.js; fi
python3 -m json.tool extension/manifest.json >/dev/null
dest=/opt/colosseum-desktop
arena=/opt/colosseum-arena/arena.py
profile=/var/lib/colosseum-desktop/profile
[[ -d "$dest" && -f "$dest/desktop-session.sh" && -f "$arena" && -d "$profile" ]]
[[ -d /run/colosseum-bridge ]]
backup=$(mktemp -d /root/colosseum-extension-backup.XXXXXX)
cp "$dest/desktop-session.sh" "$backup/desktop-session.sh"
cp "$arena" "$backup/arena.py"
restore(){
    trap - ERR
    echo "Extension upgrade failed; restoring launch script and ARENA"
    install -o root -g root -m 0755 "$backup/desktop-session.sh" "$dest/desktop-session.sh"
    install -o root -g root -m 0644 "$backup/arena.py" "$arena"
    systemctl restart colosseum-desktop colosseum-arena || true
}
trap restore ERR
install -o root -g root -m 0755 extension_bridge.py "$dest/extension_bridge.py"
install -d -o root -g root -m 0755 "$dest/extension"
install -o root -g root -m 0644 extension/{manifest.json,popup.html,popup.js,adapter.js} "$dest/extension/"
# Standard Native Messaging manifest. Only this extension may invoke the host.
cat > "$backup/native.json" <<'JSON'
{"name":"com.colosseum.arena","description":"COLOSSEUM user-operated local bridge","path":"/opt/colosseum-desktop/extension_bridge.py","type":"stdio","allowed_origins":["chrome-extension://lkkcmjdhcbdjnpkkpnafljcmhjnfimbb/"]}
JSON
for d in /etc/opt/chrome/native-messaging-hosts /etc/opt/chrome_for_testing/native-messaging-hosts /etc/chromium/native-messaging-hosts; do
    install -d -o root -g root -m 0755 "$d"
    install -o root -g root -m 0644 "$backup/native.json" "$d/com.colosseum.arena.json"
done
# Custom user data directory: documented per-user native host location.
install -d -o colosseum-desktop -g "$(id -gn colosseum-desktop)" -m 0700 "$profile/NativeMessagingHosts"
install -o root -g root -m 0644 "$backup/native.json" "$profile/NativeMessagingHosts/com.colosseum.arena.json"
install -o root -g root -m 0755 desktop-session-extension.sh "$dest/desktop-session.sh"
install -o root -g root -m 0644 arena.py "$arena"
systemctl restart colosseum-desktop colosseum-arena
ip=$(tailscale ip -4 | head -n1)
ok=0
for i in $(seq 1 30); do
    if systemctl is-active --quiet colosseum-desktop &&
      printf 'user = "admin:%s"\n' "$(cat /etc/colosseum-engine/password)" | curl --config - --max-time 4 -fsS "http://$ip:8768/api/live" 2>/dev/null | python3 -c 'import json,sys;r=json.load(sys.stdin);assert r["ok"] and r["mode"]=="extension"' 2>/dev/null; then
        ok=1;break
    fi
    sleep 1
done
[[ "$ok" == 1 ]]
trap - ERR
echo "EXTENSION BRIDGE PASS (server only; browser extension installation not tested)"
echo "Load unpacked: $dest/extension"
echo "Backup: $backup"
