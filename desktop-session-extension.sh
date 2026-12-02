#!/usr/bin/env bash
# Launch a normal, manually operated browser in a private X/VNC session.
set -euo pipefail
export DISPLAY=:91
export XAUTHORITY=/run/colosseum-desktop/Xauthority
umask 077
touch "$XAUTHORITY"
xauth -f "$XAUTHORITY" add "$DISPLAY" . "$(mcookie)"
rm -f /run/colosseum-desktop/rfb.sock
Xtigervnc "$DISPLAY" -geometry 1024x768 -depth 24 -nolisten tcp \
    -auth "$XAUTHORITY" -localhost yes -rfbport -1 \
    -rfbunixpath /run/colosseum-desktop/rfb.sock -rfbunixmode 0660 \
    -SecurityTypes VncAuth -PasswordFile "$CREDENTIALS_DIRECTORY/vncpasswd" &
xpid=$!
wm=""
browser=""
bridge=""
cleanup() {
    for pid in "$bridge" "$browser" "$wm" "$xpid"; do
        if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
    done
    wait || true
}
trap cleanup EXIT
trap 'exit 0' TERM INT
ready=0
for i in $(seq 1 50); do
    if [[ -S /run/colosseum-desktop/rfb.sock ]] && xset q >/dev/null 2>&1; then
        ready=1
        break
    fi
    kill -0 "$xpid"
    sleep .2
done
[[ $ready -eq 1 ]]
openbox --sm-disable &
wm=$!
# Do not disable Chromium's sandbox or modify authentication challenges.
"$CHROMIUM_EXECUTABLE" --user-data-dir="$HOME/profile" \
    https://chatgpt.com/ https://muse.ai/thread/new https://claude.ai/new &
browser=$!
/usr/bin/python3 -B /opt/colosseum-desktop/extension_bridge.py --server &
bridge=$!
wait -n "$xpid" "$wm" "$browser" "$bridge"
