#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
bash -n desktop-session-extension.sh
python3 -m py_compile extension_bridge.py arena.py
test_output=$(python3 extension_bridge.py --test)
printf "%s\n" "$test_output"
[[ "$test_output" == *"Extension automated relay offline regression PASS"* ]] || { echo "ERROR: offline test did not report PASS"; exit 1; }
[[ "$test_output" == *"Room isolation, history, multi-target and restore offline regression PASS"* ]] || { echo "ERROR: room regression did not report PASS"; exit 1; }
[[ "$test_output" == *"Human-approved round robin and stop regression PASS"* ]] || { echo "ERROR: round robin regression did not report PASS"; exit 1; }
[[ "$test_output" == *"Already-open chat route readiness regression PASS"* ]] || { echo "ERROR: ready route regression did not report PASS"; exit 1; }
[[ "$test_output" == *"Round payload delivery and history regression PASS"* ]] || { echo "ERROR: relay payload regression did not report PASS"; exit 1; }
python3 -m json.tool extension/manifest.json >/dev/null
if command -v node >/dev/null; then
    node --check extension/worker.js
    node --check extension/adapter.js
    node tests/foreground-relay.cjs
    python3 - <<'PY' | node --check
import ast,re
tree=ast.parse(open("arena.py",encoding="utf-8").read())
page=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="ROOM_PAGE" for t in n.targets))
script=re.search(r"<script[^>]*>(.*?)</script>",page,re.S)
assert script
print(script.group(1))
PY
else
    echo "Node absent; JavaScript syntax and foreground fixture not executed"
fi
dest=/opt/colosseum-desktop
arena=/opt/colosseum-arena/arena.py
[[ -f "$dest/extension_bridge.py" && -f "$dest/extension/manifest.json" && -f "$arena" ]]
[[ -d /run/colosseum-bridge ]]
if ! cmp -s "$dest/desktop-session.sh" desktop-session-extension.sh; then
    git show 0518223510c29493c6117d222fa299b40dec6c4c:desktop-session-extension.sh | cmp -s "$dest/desktop-session.sh" - || { echo "Unexpected desktop launch script; no files changed"; exit 1; }
fi
backup=$(mktemp -d /root/colosseum-v063-backup.XXXXXX)
cp -a "$dest/desktop-session.sh" "$backup/desktop-session.sh"
cp -a "$dest/extension" "$backup/extension"
cp -a "$dest/extension_bridge.py" "$backup/extension_bridge.py"
cp -a "$arena" "$backup/arena.py"
restore(){
    trap - ERR
    echo "Upgrade failed; restoring previous code"
    systemctl show colosseum-desktop colosseum-arena -p Id -p ActiveState -p Result --no-pager || true
    journalctl -u colosseum-desktop -u colosseum-arena --since "2 minutes ago" --no-pager | grep -Ei "Traceback|Error:|failed|exception" | grep -vEi "dbus|vulkan|gpu" | tail -n 5 | cut -c1-160 || true
    install -o root -g root -m 0755 "$backup/desktop-session.sh" "$dest/desktop-session.sh"
    install -o root -g root -m 0755 "$backup/extension_bridge.py" "$dest/extension_bridge.py"
    rm -f "$dest/extension/worker.js"
    cp -a "$backup/extension/." "$dest/extension/"
    install -o root -g root -m 0644 "$backup/arena.py" "$arena"
    systemctl restart colosseum-desktop colosseum-arena || true
}
trap restore ERR
install -o root -g root -m 0755 desktop-session-extension.sh "$dest/desktop-session.sh"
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
echo "ARENA v0.6.3 SERVER PASS"
echo "Browser opens ChatGPT, Muse and Claude on startup. Existing profile and site permissions unchanged."
echo "Reload the ARENA page. If the extension still shows 0.6.0, reload COLOSSEUM once in chrome://extensions/."
echo "Backup: $backup"
