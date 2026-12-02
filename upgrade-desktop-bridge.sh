#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]]
cd -- "$(dirname -- "$0")"
python3 -m py_compile arena.py clipboard_bridge.py
bash -n desktop-session-bridge.sh
[[ -f /opt/colosseum-desktop/desktop-session.sh && -f /opt/colosseum-arena/arena.py ]]
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends xclip
getent group colosseum-bridge >/dev/null || groupadd --system colosseum-bridge
backup=$(mktemp -d /root/colosseum-bridge-backup.XXXXXX)
a=/etc/systemd/system/colosseum-arena.service.d/60-clipboard.conf
d=/etc/systemd/system/colosseum-desktop.service.d/60-clipboard.conf
t=/etc/tmpfiles.d/colosseum-bridge.conf
for p in "$a" "$d" "$t"; do
    [[ ! -e "$p" ]] || { echo "Bridge already installed; not overwriting"; exit 1; }
done
cp /opt/colosseum-arena/arena.py "$backup/arena.py"
cp /opt/colosseum-desktop/desktop-session.sh "$backup/desktop-session.sh"
restore(){
    trap - ERR
    echo "Bridge installation failed; restoring services"
    rm -f "$a" "$d" "$t"
    install -m 0644 "$backup/arena.py" /opt/colosseum-arena/arena.py
    install -m 0755 "$backup/desktop-session.sh" /opt/colosseum-desktop/desktop-session.sh
    systemctl daemon-reload
    systemctl restart colosseum-desktop.service colosseum-arena.service || true
}
trap restore ERR
install -d "$(dirname "$a")" "$(dirname "$d")"
printf '[Service]\nSupplementaryGroups=colosseum-bridge\n' > "$a"
printf '[Service]\nSupplementaryGroups=colosseum-bridge\nReadWritePaths=/run/colosseum-bridge\n' > "$d"
printf 'd /run/colosseum-bridge 2750 colosseum-desktop colosseum-bridge -\n' > "$t"
systemd-tmpfiles --create "$t"
install -o root -g root -m 0644 clipboard_bridge.py /opt/colosseum-desktop/clipboard_bridge.py
install -o root -g root -m 0644 clipboard_bridge.py /opt/colosseum-arena/clipboard_bridge.py
install -o root -g root -m 0644 arena.py /opt/colosseum-arena/arena.py
install -o root -g root -m 0755 desktop-session-bridge.sh /opt/colosseum-desktop/desktop-session.sh
systemctl daemon-reload
systemctl restart colosseum-desktop.service colosseum-arena.service
ip=$(tailscale ip -4 | head -n1)
ok=0
for i in $(seq 1 30); do
    if runuser -u colosseum-arena -g colosseum-arena -G colosseum-bridge -- /usr/bin/python3 -B -c 'import sys;sys.path.insert(0,"/opt/colosseum-arena");from clipboard_bridge import request;assert request("ping")["ok"]' 2>/dev/null \
        && printf 'user = "admin:%s"\n' "$(cat /etc/colosseum-engine/password)" | curl --config - --max-time 3 -fsS "http://$ip:8768/api/manual" | python3 -c 'import json,sys;assert json.load(sys.stdin)["version"]=="0.3.0"' 2>/dev/null; then
        ok=1;break
    fi
    sleep 1
done
[[ "$ok" == 1 ]]
trap - ERR
echo "ARENA / desktop connector: http://$ip:8768/manual"
echo "Desktop clipboard bridge ping PASS. Existing browser profile retained."
echo "Backup: $backup"
