#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
python3 -m py_compile extension_bridge.py arena.py
test_output=$(python3 extension_bridge.py --test)
printf "%s\n" "$test_output"
[[ "$test_output" == *"Extension automated relay offline regression PASS"* ]] || { echo "ERROR: offline test did not report PASS"; exit 1; }
[[ "$test_output" == *"Room isolation, history, multi-target and restore offline regression PASS"* ]] || { echo "ERROR: room regression did not report PASS"; exit 1; }
python3 -m json.tool extension/manifest.json >/dev/null
if command -v node >/dev/null; then
    node --check extension/worker.js
    node --check extension/adapter.js
    python3 - <<'PY' | node --check
import ast,re
tree=ast.parse(open("arena.py",encoding="utf-8").read())
page=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="ROOM_PAGE" for t in n.targets))
script=re.search(r"<script[^>]*>(.*?)</script>",page,re.S)
assert script
print(script.group(1))
PY
else
    echo "Node absent; JavaScript syntax check skipped"
fi
dest=/opt/colosseum-desktop
arena=/opt/colosseum-arena/arena.py
[[ -f "$dest/extension_bridge.py" && -f "$dest/extension/manifest.json" && -f "$arena" ]]
[[ -d /run/colosseum-bridge ]]
cmp -s "$dest/desktop-session.sh" desktop-session-extension.sh || { echo "Unexpected desktop launch script; no files changed"; exit 1; }
backup=$(mktemp -d /root/colosseum-v060-backup.XXXXXX)
cp -a "$dest/extension" "$backup/extension"
cp -a "$dest/extension_bridge.py" "$backup/extension_bridge.py"
cp -a "$arena" "$backup/arena.py"
restore(){
    trap - ERR
    echo "Upgrade failed; restoring previous code"
    systemctl show colosseum-desktop colosseum-arena -p Id -p ActiveState -p Result --no-pager || true
    journalctl -u colosseum-desktop -u colosseum-arena --since "2 minutes ago" --no-pager | grep -Ei "Traceback|Error:|failed|exception" | grep -vEi "dbus|vulkan|gpu" | tail -n 5 | cut -c1-160 || true
    install -o root -g root -m 0755 "$backup/extension_bridge.py" "$dest/extension_bridge.py"
    rm -f "$dest/extension/worker.js"
    cp -a "$backup/extension/." "$dest/extension/"
    install -o root -g root -m 0644 "$backup/arena.py" "$arena"
    systemctl restart colosseum-desktop colosseum-arena || true
}
trap restore ERR
install -o root -g root -m 0755 extension_bridge.py "$dest/extension_bridge.py"
install -o root -g root -m 0644 extension/{manifest.json,adapter.js,worker.js} "$dest/extension/"
install -o root -g root -m 0644 arena.py "$arena"
systemctl restart colosseum-desktop colosseum-arena
ip=$(tailscale ip -4 | head -n1)
ok=0
for i in $(seq 1 30); do
    if systemctl is-active --quiet colosseum-desktop &&
      printf 'user = "admin:%s"\n' "$(cat /etc/colosseum-engine/password)" | curl --config - --max-time 4 -fsS "http://$ip:8768/api/live" 2>/dev/null | python3 -c 'import json,sys;r=json.load(sys.stdin);assert r["ok"] and r["mode"]=="extension-auto"' 2>/dev/null; then
        ok=1;break
    fi
    sleep 1
done
[[ "$ok" == 1 ]]
trap - ERR
echo "ARENA v0.6.0 SERVER PASS"
echo "Browser launch and profile unchanged. If extension remains offline, reload the existing COLOSSEUM extension once. No new site permissions."
echo "Open /live for the new thread UI; /live-legacy preserves the old history."
echo "Backup: $backup"
