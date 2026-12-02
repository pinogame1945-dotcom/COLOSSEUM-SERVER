#!/usr/bin/env python3
"""Explicit, user-triggered X11 clipboard transfer. No DOM access, no automated clicks."""
import json
import os
import socket
import socketserver
import subprocess
from pathlib import Path

SOCKET = "/run/colosseum-bridge/clipboard.sock"
LIMIT = 800000

def request(op, text=None):
    payload = json.dumps({"op":op,"text":text},ensure_ascii=False).encode()+b"\n"
    if len(payload)>LIMIT:
        raise ValueError("clipboard payload too large")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(6)
        s.connect(SOCKET)
        s.sendall(payload)
        with s.makefile("rb") as f:
            data=json.loads(f.readline(LIMIT+1))
    if not data.get("ok"):
        raise RuntimeError(data.get("error","clipboard unavailable"))
    return data

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(5)
        try:
            raw=self.rfile.readline(LIMIT+1)
            if len(raw)>LIMIT or not raw.endswith(b"\n"):
                raise ValueError("invalid request")
            data=json.loads(raw)
            op=data.get("op")
            if op=="ping":
                result={"ok":True}
            elif op=="put":
                text=data.get("text")
                if not isinstance(text,str) or not 1<=len(text)<=16000:
                    raise ValueError("invalid prompt")
                subprocess.run(["/usr/bin/xclip","-selection","clipboard","-in","-loops","0"],
                    input=text.encode("utf-8"),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    timeout=4,check=True)
                result={"ok":True}
            elif op=="get":
                raw=subprocess.check_output(["/usr/bin/xclip","-selection","clipboard","-out"],
                    stderr=subprocess.DEVNULL,timeout=4)
                if len(raw)>256000:
                    raise ValueError("clipboard too large")
                text=raw.decode("utf-8")
                if not 1<=len(text)<=64000:
                    raise ValueError("clipboard empty or too large")
                result={"ok":True,"text":text}
            else:
                raise ValueError("unknown action")
        except (ValueError, OSError, subprocess.SubprocessError, AttributeError):
            result={"ok":False,"error":"Clipboard unavailable, invalid, or too large"}
        try:
            self.wfile.write(json.dumps(result,ensure_ascii=False).encode()+b"\n")
        except OSError:
            pass

def main():
    p=Path(SOCKET)
    if p.exists():
        if not p.is_socket():
            raise RuntimeError("unexpected clipboard socket path")
        p.unlink()
    with socketserver.UnixStreamServer(SOCKET,Handler) as server:
        os.chmod(SOCKET,0o660)
        try:
            server.serve_forever()
        finally:
            p.unlink(missing_ok=True)

if __name__=="__main__":
    main()
