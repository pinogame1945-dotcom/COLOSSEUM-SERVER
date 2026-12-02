#!/usr/bin/env python3
"""Fixed, separately authenticated updater. Never execute downloaded code here."""
import argparse
import base64
import hashlib
import hmac
import html
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, build_opener, ProxyHandler
from urllib.parse import parse_qs

API = "https://api.github.com/repos/pinogame1945-dotcom/COLOSSEUM-SERVER"
STATE = Path("/var/lib/colosseum-deploy")
LOCK = threading.Lock()
CSRF = secrets.token_hex(32)
HTTP = build_opener(ProxyHandler({}))
HOST = ""
AUTH = ""
MESSAGE = "Ready"
SHA = re.compile(r"[0-9a-f]{40}")

def valid(s):
    if not isinstance(s, str) or not SHA.fullmatch(s):
        raise ValueError("Invalid commit SHA")
    return s

def read_json(url):
    req = Request(url, headers={"User-Agent":"COLOSSEUM-deploy/0.2", "Accept":"application/vnd.github+json"})
    with HTTP.open(req, timeout=12) as r:
        data = r.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("Response too large")
    return json.loads(data)

def atomic(path, data, mode=0o600):
    tmp = path.with_name("." + path.name + "." + secrets.token_hex(8))
    with open(tmp, "xb") as f:
        os.fchmod(f.fileno(), mode)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def selected():
    return valid(Path(os.readlink(STATE/"current")).name)

def previous():
    p = STATE/"previous"
    return valid(p.read_text().strip()) if p.exists() else None

def switch(sha):
    sha = valid(sha)
    if not (STATE/"releases"/sha/"manager.py").is_file():
        raise ValueError("Release not found")
    tmp = STATE/(".current."+secrets.token_hex(8))
    tmp.symlink_to("releases/"+sha)
    os.replace(tmp, STATE/"current")
    # Fixed systemd path unit restarts only the unprivileged manager.
    with open(STATE/"restart", "w") as f:
        f.write(secrets.token_hex(16)+"\n")
        f.flush()
        os.fsync(f.fileno())

def wait_health(sha, seconds=35):
    deadline = time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:
            # No redirects or external inputs are needed for this endpoint.
            with HTTP.open("http://"+HOST.split(":")[0]+":8765/api/status", timeout=2) as r:
                s = json.loads(r.read(16384))
            if s["release"] == sha and s["memory_total"] > 0:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False

def latest():
    return valid(read_json(API+"/commits/main")["sha"])

def tested(sha):
    runs = read_json(API+"/actions/workflows/manager-test.yml/runs?head_sha="+valid(sha)+"&status=success&event=push&per_page=20")["workflow_runs"]
    return any(r["head_sha"]==sha and r["head_branch"]=="main" and r["event"]=="push" and r["conclusion"]=="success" for r in runs)

def stage(sha):
    obj = read_json(API+"/contents/manager.py?ref="+valid(sha))
    if obj.get("type")!="file" or obj.get("encoding")!="base64":
        raise ValueError("Unexpected release payload")
    data = base64.b64decode(obj["content"])
    if len(data)>512000 or len(data)!=obj["size"]:
        raise ValueError("Invalid release size")
    blob = hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
    if blob != obj["sha"]:
        raise ValueError("Git blob verification failed")
    compile(data, "manager.py", "exec")  # syntax only, never exec
    path = STATE/"releases"/sha
    path.mkdir(mode=0o755, exist_ok=True)
    path.chmod(0o755)  # manager runs as a different UID; service umask is 077
    atomic(path/"manager.py", data, 0o644)

def recover():
    pending = STATE/"pending"
    if pending.exists():
        old = valid(pending.read_text().strip())
        switch(old)
        if not wait_health(old):
            raise RuntimeError("Interrupted deployment: restore failed")
        pending.unlink()

def deploy(sha, rollback=False):
    global MESSAGE
    old = selected()
    sha = valid(sha)
    if sha == old:
        raise ValueError("Already installed")
    if rollback:
        if sha != previous():
            raise ValueError("Rollback target changed")
    else:
        if sha != latest():
            raise ValueError("Main changed; check again")
        if not tested(sha):
            raise ValueError("GitHub Actions has not passed for this commit")
        stage(sha)
    atomic(STATE/"pending", old.encode())
    try:
        switch(sha)
        if not wait_health(sha):
            raise RuntimeError("New release failed health check")
        atomic(STATE/"previous", old.encode())
        (STATE/"pending").unlink()
        MESSAGE = "Success: "+sha[:12]
    except Exception as exc:
        switch(old)
        if wait_health(old):
            (STATE/"pending").unlink()
            MESSAGE = "Failed; automatically restored "+old[:12]
        else:
            MESSAGE = "CRITICAL: automatic restore not confirmed; use SSH"
        raise RuntimeError(MESSAGE) from exc

def job(sha, rollback):
    global MESSAGE
    try:
        deploy(sha, rollback)
    except Exception as exc:
        MESSAGE = str(exc)
    finally:
        LOCK.release()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, text, challenge=False):
        data=text.encode()
        self.send_response(status)
        if challenge:
            self.send_header("WWW-Authenticate", 'Basic realm="COLOSSEUM Deploy"')
        for key,val in {
            "Content-Type":"text/html; charset=utf-8",
            "Content-Length":str(len(data)),
            "Cache-Control":"no-store",
            "X-Frame-Options":"DENY",
            "X-Content-Type-Options":"nosniff",
            "Referrer-Policy":"same-origin",
            "Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        }.items():
            self.send_header(key,val)
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        if self.headers.get("Host")!=HOST:
            self.send(403,"Invalid host")
            return False
        if not hmac.compare_digest(self.headers.get("Authorization","").encode(), AUTH.encode()):
            self.send(401,"Authentication required",True)
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        if self.path not in ("/","/check"):
            self.send(404,"Not found"); return
        head, info = None, ""
        if self.path=="/check" and not LOCK.locked():
            try:
                head=latest()
                if head==selected():
                    info="Already current"
                elif not tested(head):
                    info="CI not passed yet"
                    head=None
                else:
                    info="CI passed"
            except Exception as exc:
                info=str(exc)
        def form(action, sha, label):
            if not sha or LOCK.locked() or sha==selected():
                return ""
            return ('<form method="post" action="/'+action+'">'
                    '<input type="hidden" name="csrf" value="'+CSRF+'">'
                    '<input type="hidden" name="sha" value="'+sha+'">'
                    '<button>'+label+' / '+sha[:12]+'</button></form>')
        page="""<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>COLOSSEUM DEPLOY</title><style>
:root{color-scheme:dark;font-family:system-ui;background:#10141c;color:#e3e8f0}
body{max-width:560px;margin:auto;padding:20px}a{color:#9cbff9}button{display:block;width:100%;padding:16px;margin:12px 0;border:1px solid #526681;border-radius:9px;font-size:16px}code{overflow-wrap:anywhere}p{line-height:1.5}</style>
<h2>COLOSSEUM DEPLOY</h2><p>更新コントローラー / 0.2.1</p>"""
        page += "<p>現在: <code>"+selected()+"</code></p>"
        page += "<p>前回: <code>"+(previous() or "なし")+"</code></p>"
        page += "<p>状態: "+html.escape("実行中" if LOCK.locked() else MESSAGE)+"</p>"
        page += '<p><a href="/check">最新版とCI結果を確認</a> / <a href="/">状態更新</a></p>'
        if head:
            page+="<p>候補: <code>"+head+"</code></p>"
        page+="<p>"+html.escape(info)+"</p>"
        page+=form("update",head,"UPDATE")
        page+=form("rollback",previous(),"ROLLBACK")
        page+='<p><a href="http://'+HOST.split(":")[0]+':8765/">監視画面へ戻る</a></p></html>'
        self.send(200,page)

    def do_POST(self):
        if not self.allowed(): return
        if self.path not in ("/update","/rollback"):
            self.send(404,"Not found"); return
        if self.headers.get("Origin") != "http://"+HOST:
            self.send(403,"Invalid origin"); return
        if self.headers.get("Content-Type")!="application/x-www-form-urlencoded":
            self.send(415,"Invalid content type"); return
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=2048: raise ValueError()
            form=parse_qs(self.rfile.read(n).decode(),max_num_fields=2)
            if not hmac.compare_digest(form["csrf"][0],CSRF): raise ValueError()
            sha=valid(form["sha"][0])
        except Exception:
            self.send(400,"Invalid request"); return
        if not LOCK.acquire(blocking=False):
            self.send(409,"Deployment already running"); return
        threading.Thread(target=job,args=(sha,self.path=="/rollback"),daemon=True).start()
        self.send(202,'<meta name="viewport" content="width=device-width"><p>更新処理を開始しました。</p><a href="/">状態を確認</a>')

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

def main():
    global HOST,AUTH
    p=argparse.ArgumentParser()
    p.add_argument("--bind",required=True)
    a=p.parse_args()
    ip=ipaddress.IPv4Address(a.bind)
    if ip not in ipaddress.IPv4Network("100.64.0.0/10"):
        p.error("Tailscale address required")
    HOST=str(ip)+":8766"
    password=(Path(os.environ["CREDENTIALS_DIRECTORY"])/"password").read_text().strip()
    if len(password)<24: raise ValueError("Invalid deployment credential")
    AUTH="Basic "+base64.b64encode(("admin:"+password).encode()).decode()
    recover()
    with ThreadingHTTPServer((str(ip),8766),Handler) as server:
        server.serve_forever()

if __name__=="__main__":
    main()
