#!/usr/bin/env python3
"""COLOSSEUM MANAGER: read-only, private-network system dashboard."""
import argparse
import ipaddress
import json
import os
import shutil
import stat
import time
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from collections import deque

VERSION = "0.4.0"
RELEASE = os.path.basename(os.path.dirname(os.path.realpath(__file__)))
LOCK = Lock()
PREVIOUS = None
EVENT_LOCK = Lock()
EVENTS = deque(maxlen=300)
JST = timezone(timedelta(hours=9))

def event(kind, detail):
    entry = dict(time=datetime.now(JST).isoformat(timespec="seconds"), kind=kind, detail=detail)
    with EVENT_LOCK:
        EVENTS.append(entry)

def events():
    with EVENT_LOCK:
        return list(EVENTS)

def diagnostic():
    return dict(status=status(), events=events(), scope="Manager process only; volatile; no credentials, request headers or client addresses")

LAB_REPORT = "/var/lib/colosseum-browser-lab/report.json"

def lab_report():
    try:
        with os.fdopen(os.open(LAB_REPORT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            meta = os.fstat(f.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > 262144:
                raise ValueError("Invalid report file")
            data = f.read(262145)
        if len(data) > 262144:
            raise ValueError("Report too large")
        report = json.loads(data)
        if not isinstance(report, dict) or report.get("state") not in ("RUNNING", "PASS", "FAIL"):
            raise ValueError("Invalid report")
        return report
    except FileNotFoundError:
        return {"state":"NOT_READY"}
    except (OSError, ValueError):
        return {"state":"UNAVAILABLE"}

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

def network():
    result = []
    with open("/proc/net/dev", encoding="utf-8") as f:
        for line in f:
            if ":" not in line:
                continue
            name, raw = line.split(":", 1)
            name = name.strip()
            values = raw.split()
            if name != "lo" and len(values) >= 16:
                result.append(dict(name=name, rx_bytes=int(values[0]), tx_bytes=int(values[8])))
    return result

def status():
    m = memory()
    d = shutil.disk_usage("/")
    with open("/proc/uptime", encoding="utf-8") as f:
        uptime = int(float(f.read().split()[0]))
    return dict(version=VERSION, release=RELEASE, cpu_percent=cpu(), cpu_count=os.cpu_count(),
                memory_total=m["MemTotal"], memory_used=m["MemTotal"]-m["MemAvailable"],
                swap_total=m["SwapTotal"], swap_used=m["SwapTotal"]-m["SwapFree"],
                disk_total=d.total, disk_used=d.used, disk_free=d.free,
                uptime_seconds=uptime, load=list(os.getloadavg()),
                network=network(), sample_monotonic=time.monotonic(),
                server_time=datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds"),
                manager_pid=os.getpid(), process_count=sum(x.isdecimal() for x in os.listdir("/proc")))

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
canvas{width:100%;height:120px;display:block;margin:12px 0 4px}.netrow{padding:10px 0;border-top:1px solid #344052;font-size:13px;overflow-wrap:anywhere}.legend{font-size:12px;color:#a7b4c8}.legend b{color:#81a9eb}.legend strong{color:#6dd6ad}
button,.action{display:inline-block;border:1px solid #526681;border-radius:8px;padding:10px 12px;color:#c2d8ff;background:#202c3c;text-decoration:none;font:inherit;cursor:pointer;margin:4px 4px 4px 0}#events{max-height:260px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.6 monospace;color:#b9c8dc}.actions{margin:8px 0}
</style></head><body><h1>COLOSSEUM MANAGER</h1><div class="sub">SERVER CONTROL / v0.4.0 / MONITOR</div>
<div class="grid">
<div class="card"><div class="label">CPU</div><div class="val" id="cpu">--</div><progress id="cp" max="100"></progress><div class="detail" id="cores"></div></div>
<div class="card"><div class="label">MEMORY</div><div class="val" id="mem">--</div><progress id="mp" max="100"></progress><div class="detail" id="mt"></div></div>
<div class="card"><div class="label">DISK</div><div class="val" id="disk">--</div><progress id="dp" max="100"></progress><div class="detail" id="dt"></div></div>
<div class="card"><div class="label">SWAP</div><div class="val" id="swap">--</div><progress id="sp" max="100"></progress><div class="detail" id="st"></div></div>
<div class="card wide"><div class="label">RESOURCE HISTORY / 直近約3分</div><canvas id="history" width="560" height="120" aria-label="CPUとメモリの使用率"></canvas><div class="legend"><b>CPU</b> / <strong>MEMORY</strong> ・0〜100%・画面を開いている間のみ</div></div>
<div class="card wide"><div class="label">NETWORK / インターフェース別</div><div id="network" class="detail">計測中</div><div class="detail">VPNと物理NICを合算しない</div></div>
<div class="card wide"><div class="label">SERVER / JST</div><div class="val" id="clock">--</div><div class="detail" id="processes"></div></div>
<div class="card wide"><div class="label">UPTIME</div><div class="val" id="uptime">--</div><div class="detail" id="load"></div></div></div>
<section class="card" style="margin-top:12px"><div class="label">BROWSER LAB / オフライン検証</div><div id="lab-state" class="val">--</div><div class="detail" id="lab-meta"></div><div id="lab-tests"></div><div id="lab-samples"></div><a class="action" href="/download/browser-lab.json" download>検証レポート保存</a></section>
<section class="card" style="margin-top:12px"><div class="label">MANAGER LOG / 診断</div><div class="detail">最大300件・再起動で消去・MANAGER自身のイベントのみ</div><div class="actions"><button type="button" id="log-refresh">ログ更新</button><a class="action" href="/download/diagnostics.json" download>診断ログ保存</a></div><pre id="events">計測中...</pre></section>
<p><a id="arena" class="action" href="#">COLOSSEUM ARENA / 会話画面</a></p><p><a id="engine" class="action" href="#">BROWSER ENGINE / ブラウザ操作</a></p><p><a id="deploy" class="action" href="#">更新・ロールバック / UPDATE</a></p><div id="connection" role="status">接続中...</div>
<script>
document.getElementById('arena').href='http://'+location.hostname+':8768/';
document.getElementById('engine').href='http://'+location.hostname+':8767/';
document.getElementById('deploy').href='http://'+location.hostname+':8766/';
const el=id=>document.getElementById(id), set=(id,v)=>el(id).textContent=v;
async function refreshLab(){
 try{
 const r=await fetch('/api/browser-lab',{cache:'no-store'});if(!r.ok)throw Error('HTTP');
 const a=await r.json();
 set('lab-state',a.state);
 set('lab-meta',a.updated_at?'更新 '+a.updated_at+' / Chromium '+(a.chromium||'--')+' / Playwright '+(a.playwright||'--'):'検証サービスのレポート待ち');
 const tests=el('lab-tests'),samples=el('lab-samples');tests.replaceChildren();samples.replaceChildren();
 for(const t of (a.tests||[])){const row=document.createElement('div');row.className='netrow';row.textContent=t.status+' | '+t.name+' | '+t.detail;tests.append(row);}
 for(const t of (a.samples||[])){const row=document.createElement('div');row.className='netrow';row.textContent=t.phase+' | peak '+t.peak_mib+' MiB | CPU '+t.mean_cpu_cores+' cores | '+t.duration_s+'s';samples.append(row);}
 }catch(e){set('lab-state','UNAVAILABLE');}
 finally{setTimeout(refreshLab,5000);}
}
refreshLab();
async function refreshLogs(){
 try{
 const r=await fetch('/api/events',{cache:'no-store'});if(!r.ok)throw Error('HTTP');
 const data=await r.json();
 set('events',data.events.slice().reverse().map(x=>x.time+' '+x.kind+' '+x.detail).join('\\n')||'ログなし');
 }catch(e){set('events','ログ取得失敗');}
}
el('log-refresh').addEventListener('click',refreshLogs);
refreshLogs();
const gib=n=>(n/1073741824).toFixed(2)+' GiB';
function meter(id,v,t){el(id).value=t?100*v/t:0;}
const history=[];let lastNetwork=null;
function chart(s){
 history.push([s.cpu_percent,100*s.memory_used/s.memory_total]);if(history.length>60)history.shift();
 const c=el('history'),x=c.getContext('2d'),w=c.width,h=c.height;
 x.clearRect(0,0,w,h);x.strokeStyle='#344052';x.lineWidth=1;
 for(let i=0;i<=4;i++){x.beginPath();x.moveTo(0,i*(h-2)/4+1);x.lineTo(w,i*(h-2)/4+1);x.stroke();}
 ['#81a9eb','#6dd6ad'].forEach((color,k)=>{
 x.strokeStyle=color;x.lineWidth=2;x.beginPath();let started=false;
 history.forEach((point,i)=>{if(point[k]===null){started=false;return;}const px=i*(w-2)/59+1,py=h-1-Math.max(0,Math.min(100,point[k]))*(h-2)/100;if(started)x.lineTo(px,py);else x.moveTo(px,py);started=true;});x.stroke();
 });
}
function bytes(n){return n>=1073741824?(n/1073741824).toFixed(2)+' GiB':n>=1048576?(n/1048576).toFixed(2)+' MiB':n>=1024?(n/1024).toFixed(1)+' KiB':Math.round(n)+' B';}
function net(s){
 const box=el('network');box.replaceChildren();
 const dt=lastNetwork?s.sample_monotonic-lastNetwork.t:0;
 for(const n of s.network){
 const old=lastNetwork?.items.find(v=>v.name===n.name);
 const rate=old&&dt>0&&n.rx_bytes>=old.rx_bytes&&n.tx_bytes>=old.tx_bytes?' / '+bytes((n.rx_bytes-old.rx_bytes)/dt)+'/s ↓ '+bytes((n.tx_bytes-old.tx_bytes)/dt)+'/s ↑':' / 計測中';
 const row=document.createElement('div');row.className='netrow';row.textContent=n.name+' | ↓ '+bytes(n.rx_bytes)+' ↑ '+bytes(n.tx_bytes)+rate;box.append(row);
 }
 if(!s.network.length)box.textContent='インターフェースなし';
 lastNetwork={t:s.sample_monotonic,items:s.network};
}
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
 chart(s);net(s);set('clock',s.server_time.replace('T',' ').slice(0,19));set('processes','MANAGER: RUNNING / PID '+s.manager_pid+' / '+s.process_count+' processes');
 set('connection','ONLINE / '+s.version+' / '+s.release.slice(0,12)+' / '+new Date().toLocaleTimeString());
}catch(e){set('connection','OFFLINE / 更新失敗');}
finally{setTimeout(refresh,3000);}
}refresh();
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        attachment = False
        if self.path == "/":
            event("INFO", "Dashboard opened")
            payload, kind = PAGE.encode(), "text/html; charset=utf-8"
        elif self.path == "/api/status":
            try:
                payload, kind = json.dumps(status()).encode(), "application/json"
            except Exception as exc:
                event("ERROR", "Status collection failed: "+type(exc).__name__)
                self.send_error(503, "Status unavailable")
                return
        elif self.path in ("/api/browser-lab", "/download/browser-lab.json"):
            payload, kind = json.dumps(lab_report(), ensure_ascii=False, indent=2).encode(), "application/json; charset=utf-8"
            attachment = self.path.startswith("/download/")
        elif self.path == "/api/events":
            payload, kind = json.dumps({"events":events()}).encode(), "application/json"
        elif self.path == "/download/diagnostics.json":
            try:
                event("INFO", "Diagnostic export requested")
                payload, kind = json.dumps(diagnostic(), ensure_ascii=False, indent=2).encode(), "application/json; charset=utf-8"
                attachment = True
            except Exception as exc:
                event("ERROR", "Diagnostic collection failed: "+type(exc).__name__)
                self.send_error(503, "Diagnostics unavailable")
                return
        elif self.path == "/health":
            payload, kind = b"ok\n", "text/plain"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        if attachment:
            filename = "colosseum-browser-lab.json" if self.path == "/download/browser-lab.json" else "colosseum-manager-diagnostics.json"
            self.send_header("Content-Disposition", 'attachment; filename="'+filename+'"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)
    def log_message(self, fmt, *args):
        pass
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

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
        event("INFO", "Manager started: "+VERSION+" / "+RELEASE[:12])
        server.serve_forever()

if __name__ == "__main__":
    main()
