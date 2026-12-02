#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]]
cd -- "$(dirname -- "$0")"
python3 -m py_compile arena.py
python3 - <<'PY'
import arena
assert arena.VERSION == "0.4.1"
assert "v"+arena.VERSION+" /" in arena.LIVE_PAGE
assert r'"YOU\n"+j.prompt' in arena.LIVE_PAGE
assert r'j.agent+"\n"+j.reply' in arena.LIVE_PAGE
print("Rendered JavaScript escaping PASS")
PY
if command -v node >/dev/null; then
    python3 -c 'import arena,re; print(re.search(r"<script[^>]*>(.*?)</script>",arena.LIVE_PAGE,re.S).group(1))' | node --check
fi
dest=/opt/colosseum-arena/arena.py
backup=$(mktemp /root/colosseum-arena-ui-backup.XXXXXX)
cp "$dest" "$backup"
restore(){
    trap - ERR
    install -m 0644 "$backup" "$dest"
    systemctl restart colosseum-arena
    echo "UI update failed; previous version restored"
}
trap restore ERR
install -o root -g root -m 0644 arena.py "$dest"
systemctl restart colosseum-arena
ip=$(tailscale ip -4 | head -n1)
ok=0
for i in $(seq 1 15); do
    if printf 'user = "admin:%s"\n' "$(cat /etc/colosseum-engine/password)" | curl --config - --max-time 3 -fsS "http://$ip:8768/live" 2>/dev/null | grep -F 'v0.4.1 /' >/dev/null; then
        ok=1;break
    fi
    sleep 1
done
if [[ "$ok" != 1 ]]; then
    echo "Health check failed: Live page version not confirmed"
    systemctl status colosseum-arena --no-pager -l || true
    journalctl -u colosseum-arena -n 15 --no-pager || true
    false
fi
trap - ERR
echo "LIVE ARENA UI v0.4.1 PASS: http://$ip:8768/live"
echo "Desktop not restarted."
