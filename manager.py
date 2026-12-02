#!/usr/bin/env python3
"""COLOSSEUM MANAGER: read-only, private-network system dashboard."""
import argparse
import ipaddress
import json
import os
import shutil
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

VERSION = "0.2.0"
RELEASE = os.path.basename(os.path.dirname(os.path.realpath(__file__)))
LOCK = Lock()
PREVIOUS = None

def memory():
    with open("/proc/meminfo", encoding="utf-8") as f:
        values = {line.split(":")[0]: int(line.split()[1])*1024
                  for line in f if line.split(":")[0] in
                  ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")}
    return values

def cpu():
    global PREVIOUS
    with LOCK:
        with open("/proc/stat", encoding="utf-8") as f:
            v = list(map(int, f.readline().split()[1:9]))
        now = (sum(v), v[3] + v[4])
        old, PREVIOUS = PREVIOUS, now
        if old is None or now[0] <= old[0]:
            return None
        return round(max(0, min(100, 100*(1-(now[1]-old[1])/(now[0]-old[0])))), 1)

def status():
    m = memory()
    d = shutil.disk_usage("/")
    with open("/proc/uptime", encoding="utf-8") as f:
        uptime = int(float(f.read().split()[0]))
    return dict(version=VERSION, release=RELEASE, cpu_percent=cpu(), cpu_count=os.cpu_count(),
                memory_total=m["MemTotal"], memory_used=m["MemTotal"]-m["MemAvailable"],
                swap_total=m["SwapTotal"], swap_used=m["SwapTotal"]-m["SwapFree"],
                disk_total=d.total, disk_used=d.used, disk_free=d.free,
                uptime_seconds=uptime, load=list(os.getloadavg()))

PAGE = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>COLOSSEUM MANAGER</title>
<style>
:root{color-scheme:dark;font-family:system-ui,sans-serif;background:#10141c;color:#e3e8f0}
body{margin:0 auto;max-width:680px;padding:20px}h1{font-size:22px;margin:0 0 4px;letter-spacing:.04em}
.sub{color:#a7b4c8;font-size:13px;margin-bottom:24px}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.card{background:#1a2230;border:1px solid #344052;border-radius:12px;padding:16px;min-width:0}.label{font-size:12px;color:#9fadc2;letter-spacing:.08em}
.val{font-size:22px;font-weight:650;margin:9px 0;overflow-wrap:anywhere}.detail{font-size:12px;color:#a7b4c8}
progress{width:100%;height:8px;accent-color:#81a9eb}.wide{grid-column:1/-1}#connection{margin:16px 0;color:#a7b4c8}
</style></head><body><h1>COLOSSEUM MANAGER</h1><div class="sub">SERVER CONTROL / v0.2.0 / MONITOR</div>
<div class="grid">
<div class="card"><div class="label">CPU</div><div class="val" id="cpu">--</div><progress id="cp" max="100"></progress><div class="detail" id="cores"></div></div>
<div class="card"><div class="label">MEMORY</div><div class="val" id="mem">--</div><progress id="mp" max="100"></progress><div class="detail" id="mt"></div></div>
<div class="card"><div class="label">DISK</div><div class="val" id="disk">--</div><progress id="dp" max="100"></progress><div class="detail" id="dt"></div></div>
<div class="card"><div class="label">SWAP</div><div class="val" id="swap">--</div><progress id="sp" max="100"></progress><div class="detail" id="st"></div></div>
<div class="card wide"><div class="label">UPTIME</div><div class="val" id="uptime">--</div><div class="detail" id="load"></div></div></div>
<p><a id="deploy" style="color:#81a9eb" href="#">更新・ロールバック / UPDATE</a></p><div id="connection" role="status">接続中...</div>
<script>
document.getElementById('deploy').href='http://'+location.hostname+':8766/';
const el=id=>document.getElementById(id), set=(id,v)=>el(id).textContent=v;
const gib=n=>(n/1073741824).toFixed(2)+' GiB';
function meter(id,v,t){el(id).value=t?100*v/t:0;}
async function refresh(){
try{
 const r=await fetch('/api/status',{cache:'no-store'});if(!r.ok)throw Error('HTTP '+r.status);
 const s=await r.json();
 set('cpu',s.cpu_percent===null?'計測中':s.cpu_percent.toFixed(1)+'%');meter('cp',s.cpu_percent||0,100);set('cores',s.cpu_count+' vCPU');
 set('mem',gib(s.memory_used));meter('mp',s.memory_used,s.memory_total);set('mt','/ '+gib(s.memory_total));
 set('disk',gib(s.disk_used));meter('dp',s.disk_used,s.disk_total);set('dt','空き '+gib(s.disk_free));
 set('swap',gib(s.swap_used));meter('sp',s.swap_used,s.swap_total);set('st','/ '+gib(s.swap_total));
 const u=s.uptime_seconds;set('uptime',Math.floor(u/86400)+'日 '+Math.floor(u%86400/3600)+'時間 '+Math.floor(u%3600/60)+'分');
 set('load','Load average: '+s.load.map(x=>x.toFixed(2)).join(' / '));
 set('connection','ONLINE / '+s.version+' / '+s.release.slice(0,12)+' / '+new Date().toLocaleTimeString());
}catch(e){set('connection','OFFLINE / 更新失敗');}
finally{setTimeout(refresh,3000);}
}refresh();
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            payload, kind = PAGE.encode(), "text/html; charset=utf-8"
        elif self.path == "/api/status":
            payload, kind = json.dumps(status()).encode(), "application/json"
        elif self.path == "/health":
            payload, kind = b"ok\n", "text/plain"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)
    def log_message(self, fmt, *args):
        pass

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bind", required=True)
    p.add_argument("--port", type=int, default=8765)
    a = p.parse_args()
    ip = ipaddress.IPv4Address(a.bind)
    if ip not in ipaddress.IPv4Network("100.64.0.0/10"):
        p.error("Bind address must be a Tailscale IPv4 address")
    cpu()
    print(f"COLOSSEUM MANAGER {VERSION} starting on {ip}:{a.port}", flush=True)
    with ThreadingHTTPServer((str(ip), a.port), Handler) as server:
        server.serve_forever()

if __name__ == "__main__":
    main()
