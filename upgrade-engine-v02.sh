#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root"; exit 1; }
cd -- "$(dirname -- "$0")"
dest=/opt/colosseum-engine
[[ -f "$dest/browser_engine.py" && -f "$dest/engine_gateway.py" ]]
python3 -m py_compile browser_engine.py engine_gateway.py
backup=$(mktemp -d /root/colosseum-engine-backup.XXXXXX)
cp "$dest/browser_engine.py" "$dest/engine_gateway.py" "$backup/"
restore() {
    echo "Upgrade failed; restoring previous engine files"
    systemctl stop colosseum-engine-gateway.service colosseum-engine.service || true
    install -o root -g root -m 0644 "$backup/browser_engine.py" "$backup/engine_gateway.py" "$dest/"
    systemctl start colosseum-engine.service colosseum-engine-gateway.service
}
trap restore ERR
systemctl stop colosseum-engine-gateway.service colosseum-engine.service
install -o root -g root -m 0644 browser_engine.py engine_gateway.py "$dest/"
systemctl start colosseum-engine.service colosseum-engine-gateway.service
ip=$(tailscale ip -4 | head -n1)
ok=0
for i in $(seq 1 30); do
    if curl --max-time 2 -fsS --unix-socket /run/colosseum-engine/control.sock http://localhost/status | python3 -c 'import json,sys;assert json.load(sys.stdin)["version"]=="0.2.0"' 2>/dev/null && [[ $(curl --max-time 2 -s -o /dev/null -w '%{http_code}' "http://$ip:8767/" || true) == 401 ]]; then
        ok=1
        break
    fi
    sleep 1
done
[[ $ok -eq 1 ]]
trap - ERR
echo "REMOTE BROWSER v0.2.0 ready: http://$ip:8767/"
echo "Existing password and profiles retained; start slots again."
echo "Backup: $backup"
