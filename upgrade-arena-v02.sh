#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
dest=/opt/colosseum-arena/arena.py
[[ -f "$dest" ]]
python3 -m py_compile arena.py
backup=$(mktemp /root/colosseum-arena-backup.XXXXXX)
cp "$dest" "$backup"
restore() {
    echo "Upgrade failed; restoring previous program"
    install -o root -g root -m 0644 "$backup" "$dest"
    systemctl restart colosseum-arena.service
}
trap restore ERR
install -o root -g root -m 0644 arena.py "$dest"
systemctl restart colosseum-arena.service
ip=$(tailscale ip -4 | head -n1)
ok=0
for i in $(seq 1 20); do
    if printf 'user = "admin:%s"\n' "$(cat /etc/colosseum-engine/password)" | curl --config - --max-time 3 -fsS "http://$ip:8768/api/manual" | python3 -c 'import json,sys; assert json.load(sys.stdin)["version"]=="0.2.0"' 2>/dev/null; then
        ok=1
        break
    fi
    sleep 1
done
[[ "$ok" == 1 ]]
trap - ERR
echo "ARENA CONNECTOR: http://$ip:8768/manual"
echo "Existing credentials and conversation history retained."
echo "Program backup: $backup"
