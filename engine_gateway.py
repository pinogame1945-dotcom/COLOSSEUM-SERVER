#!/usr/bin/env python3
"""Authenticated tailnet-only gateway for the offline browser engine."""
import argparse
import base64
import hmac
import html
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

SOCKET="/run/colosseum-engine/control.sock"
HOST=""
AUTH=""
CSRF=secrets.token_hex(32)
LOCK=threading.Lock()
PORT=8767

class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(45)
        self.sock.connect(SOCKET)

def call(method,path):
    conn=UnixHTTP("localhost",timeout=45)
    try:
        conn.request(method,path,body=b"" if method=="POST" else None)
        r=conn.getresponse()
        data=r.read(2_000_001)
        if len(data)>2_000_000: raise ValueError("Response too large")
        return r.status,data
    finally:
        conn.close()

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)
    def log_message(self,*args): pass
    def send(self,code,data,kind="text/html; charset=utf-8",challenge=False):
        if isinstance(data,str): data=data.encode()
        self.send_response(code)
        if challenge: self.send_header("WWW-Authenticate",'Basic realm="COLOSSEUM Browser Engine"')
        for k,v in {"Content-Type":kind,"Content-Length":str(len(data)),"Cache-Control":"no-store","X-Frame-Options":"DENY","X-Content-Type-Options":"nosniff","Referrer-Policy":"same-origin","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"}.items():
            self.send_header(k,v)
        self.end_headers()
        self.wfile.write(data)
    def allowed(self):
        if self.headers.get("Host")!=HOST:
            self.send(403,"Invalid host");return False
        if not hmac.compare_digest(self.headers.get("Authorization","").encode(),AUTH.encode()):
            self.send(401,"Authentication required",challenge=True);return False
        return True
    def do_GET(self):
        if not self.allowed(): return
        if self.path!="/" and not re.fullmatch(r"/shot/[1-4]",self.path):
            self.send(404,"Not found");return
        if not LOCK.acquire(blocking=False):
            self.send(503,'Engine busy. <a href="/">Retry</a>');return
        try:
            if self.path.startswith("/shot/"):
                code,data=call("GET",self.path)
                self.send(code,data,"image/png" if code==200 else "application/json");return
            code,data=call("GET","/status")
            if code!=200: raise RuntimeError()
            info=json.loads(data)
            page="""<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>COLOSSEUM BROWSER ENGINE</title><style>
:root{color-scheme:dark;font-family:system-ui;background:#10141c;color:#e3e8f0}body{max-width:640px;margin:auto;padding:16px}section{border:1px solid #344052;border-radius:12px;padding:14px;margin:12px 0;background:#1a2230}button,a{display:inline-block;padding:12px;color:#bcd5ff}button{margin:4px;border:1px solid #526681;border-radius:8px;font-size:15px}form{display:inline}small{color:#a7b4c8}</style>
<h2>BROWSER ENGINE</h2><p>OFFLINE FIXTURE / v0.1.0</p><p><a href="/">状態更新</a></p>"""
            for s in info["slots"]:
                i=int(s["slot"])
                if i not in range(1,5): continue
                page+="<section><h3>SLOT "+str(i)+" / "+html.escape(str(s["state"]))+"</h3>"
                page+="<p>Profile loads: "+html.escape(str(s["profile_loads"]))+" / Restarts: "+str(int(s["restarts"]))+"<br>Uptime: "+str(int(s["uptime_s"]))+"s / "+html.escape(str(s["error"]))+"</p>"
                for action in ("start","stop","restart"):
                    page+='<form method="post" action="/'+action+'/'+str(i)+'"><input type="hidden" name="csrf" value="'+CSRF+'"><button>'+action.upper()+'</button></form>'
                if s["state"]=="RUNNING":
                    page+='<p><a href="/shot/'+str(i)+'">SCREENSHOT</a></p>'
                page+="</section>"
            page+='<p><a href="http://'+HOST.split(":")[0]+':8765/">MANAGER</a></p>'
            self.send(200,page)
        except Exception:
            self.send(503,'Engine unavailable. <a href="/">Retry</a>')
        finally:
            LOCK.release()
    def do_POST(self):
        if not self.allowed(): return
        if not re.fullmatch(r"/(start|stop|restart)/[1-4]",self.path):
            self.send(404,"Not found");return
        if self.headers.get("Origin")!="http://"+HOST:
            self.send(403,"Invalid origin");return
        if self.headers.get("Content-Type")!="application/x-www-form-urlencoded":
            self.send(415,"Invalid content type");return
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=256: raise ValueError()
            form=parse_qs(self.rfile.read(n).decode(),max_num_fields=1,strict_parsing=True)
            if not hmac.compare_digest(form["csrf"][0],CSRF): raise ValueError()
        except Exception:
            self.send(400,"Invalid request");return
        if not LOCK.acquire(blocking=False):
            self.send(409,'Engine busy. <a href="/">Retry</a>');return
        try:
            code,data=call("POST",self.path)
            if code!=200: raise RuntimeError()
            self.send(200,'<meta name="viewport" content="width=device-width"><p>操作を受け付けました。状態を確認してください。</p><a href="/">状態を確認</a>')
        except Exception:
            self.send(503,'Engine unavailable. <a href="/">Retry</a>')
        finally:
            LOCK.release()

def main():
    global HOST,AUTH
    p=argparse.ArgumentParser()
    p.add_argument("--bind",required=True)
    a=p.parse_args()
    ip=ipaddress.IPv4Address(a.bind)
    if ip not in ipaddress.IPv4Network("100.64.0.0/10"): p.error("Tailscale IPv4 required")
    HOST=str(ip)+":"+str(PORT)
    password=(Path(os.environ["CREDENTIALS_DIRECTORY"])/"password").read_text().strip()
    if len(password)<24: raise ValueError("Invalid credential")
    AUTH="Basic "+base64.b64encode(("admin:"+password).encode()).decode()
    with ThreadingHTTPServer((str(ip),PORT),Handler) as server:
        server.serve_forever()

if __name__=="__main__": main()
