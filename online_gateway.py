#!/usr/bin/env python3
"""Manual online browser viewer; no automated conversation or extraction."""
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

SOCKET="/run/colosseum-online/control.sock"
HOST=""
AUTH=""
CSRF=secrets.token_hex(32)
LOCK=threading.Lock()
PORT=8769

class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(55)
        self.sock.connect(SOCKET)

def call(method,path,body=None,frame=False):
    conn=UnixHTTP("localhost",timeout=55)
    try:
        conn.request(method,path,body=body if body is not None else (b"" if method=="POST" else None),headers={"Content-Type":"application/json"} if body is not None else {})
        r=conn.getresponse()
        data=r.read(2_000_001)
        if len(data)>2_000_000: raise ValueError("Response too large")
        return (r.status,data,r.getheader("X-Frame-Token")) if frame else (r.status,data)
    finally:
        conn.close()

REMOTE = """<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>REMOTE BROWSER</title><style>
:root{color-scheme:dark;font:16px system-ui;background:#10141c;color:#e3e8f0}body{max-width:800px;margin:auto;padding:12px}a{color:#9cbff9}button,select,input{font:inherit;padding:10px;border:1px solid #526681;border-radius:8px;background:#1a2230;color:#e3e8f0;max-width:100%;box-sizing:border-box}button{margin:3px}#screen{display:block;width:100%;height:auto;touch-action:none;user-select:none;background:#1a2230;border-radius:8px;min-height:60px}#text{width:100%;margin:8px 0}.bar{display:flex;flex-wrap:wrap;align-items:center;gap:4px;margin:8px 0}#status{font-size:13px;color:#a7b4c8;min-height:22px}h2{margin:10px 0}
</style><body><h2>ONLINE BROWSER / ChatGPT</h2><p><a href="/">管理画面</a></p>
<div id="status" role="status">接続中</div><img id="screen" alt="サーバー上のブラウザ画面" draggable="false">
<div class="bar"><button id="refresh">画面更新</button><button id="up">↑</button><button id="down">↓</button><button id="enter">Enter</button><button id="back">Backspace</button><button id="tab">Tab</button><button id="nexttab">次のタブ</button></div>
<input id="text" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="500" placeholder="入力欄をタップしてから、ここに文字を入力"><button id="insert">文字転送</button><label><input id="secret" type="checkbox">入力文字を隠す</label>
<div class="bar"><select id="size"><option value="720,720">720 × 720</option><option value="390,844">390 × 844</option><option value="1024,768">1024 × 768</option></select><button id="resize">画面サイズ変更</button></div>
<p>タップでクリック、上下スワイプでスクロール。自動更新は約1秒間隔。手動接続試験専用。認証や確認画面は通常どおり手動で操作してください。</p>
<script nonce="__NONCE__">
const slot=__SLOT__,csrf="__CSRF__",el=id=>document.getElementById(id),img=el('screen');
let token=null,busy=false,drag=null,objectUrl=null;
const status=t=>el('status').textContent=t;
async function frame(){
 if(busy||drag||document.hidden)return;
 busy=true;
 try{await getFrame();}catch(e){token=null;status('画面取得失敗 / '+e.message);}finally{busy=false;}
}
async function getFrame(){
 const r=await fetch('/frame/'+slot,{cache:'no-store'});
 if(!r.ok)throw Error('HTTP '+r.status);
 const next=r.headers.get('X-Frame-Token');
 if(!next)throw Error('frame token missing');
 const url=URL.createObjectURL(await r.blob());
 try{
 const preview=new Image();preview.src=url;await preview.decode();
 img.src=url;if(objectUrl)URL.revokeObjectURL(objectUrl);objectUrl=url;token=next;
 status('ONLINE / SLOT '+slot+' / '+new Date().toLocaleTimeString());
 }catch(e){URL.revokeObjectURL(url);throw e;}
}
async function input(data){
 if(busy||!token){status('画面更新中 / 再操作してください');return;}
 busy=true;
 try{
 const r=await fetch('/input/'+slot,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify({...data,frame:token})});
 token=null;
 if(!r.ok)throw Error('HTTP '+r.status);
 await new Promise(r=>setTimeout(r,180));
 await getFrame();
 }catch(e){token=null;status('操作失敗 / '+e.message+' / 再操作してください');}
 finally{busy=false;}
}
img.addEventListener('pointerdown',e=>{if(busy||!token||!img.naturalWidth)return;e.preventDefault();drag={id:e.pointerId,x:e.clientX,y:e.clientY,token};img.setPointerCapture(e.pointerId);});
img.addEventListener('pointercancel',()=>{drag=null;});
img.addEventListener('pointerup',e=>{
 if(!drag||drag.id!==e.pointerId)return;
 const d=drag;drag=null;if(d.token!==token)return;
 const dy=e.clientY-d.y;
 if(Math.abs(dy)>20){input({kind:'scroll',delta:Math.max(-1200,Math.min(1200,Math.round(-dy*2)))});return;}
 const r=img.getBoundingClientRect();
 const x=Math.max(0,Math.min(img.naturalWidth-1,Math.floor((e.clientX-r.left)*img.naturalWidth/r.width)));
 const y=Math.max(0,Math.min(img.naturalHeight-1,Math.floor((e.clientY-r.top)*img.naturalHeight/r.height)));
 input({kind:'tap',x,y});
});
el('refresh').onclick=frame;
el('up').onclick=()=>input({kind:'scroll',delta:-350});
el('down').onclick=()=>input({kind:'scroll',delta:350});
el('enter').onclick=()=>input({kind:'key',key:'Enter'});
el('back').onclick=()=>input({kind:'key',key:'Backspace'});
el('tab').onclick=()=>input({kind:'key',key:'Tab'});
el('nexttab').onclick=()=>input({kind:'tab'});
el('secret').onchange=()=>{el('text').type=el('secret').checked?'password':'text';};
el('insert').onclick=()=>{const text=el('text').value;if(text&&!busy&&token){el('text').value='';input({kind:'text',text});}};
el('resize').onclick=()=>{const [width,height]=el('size').value.split(',').map(Number);input({kind:'resize',width,height});};
frame();setInterval(frame,1000);document.addEventListener('visibilitychange',frame);
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)
    def log_message(self,*args): pass
    def send(self,code,data,kind="text/html; charset=utf-8",challenge=False,nonce=None,frame=None):
        if isinstance(data,str): data=data.encode()
        self.send_response(code)
        if challenge: self.send_header("WWW-Authenticate",'Basic realm="COLOSSEUM Online Browser"')
        if frame: self.send_header("X-Frame-Token",frame)
        csp="default-src 'none'; style-src 'unsafe-inline'; img-src 'self' blob:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        if nonce: csp+="; script-src 'nonce-"+nonce+"'; connect-src 'self'"
        for k,v in {"Content-Type":kind,"Content-Length":str(len(data)),"Cache-Control":"no-store","X-Frame-Options":"DENY","X-Content-Type-Options":"nosniff","Referrer-Policy":"same-origin","Content-Security-Policy":csp}.items():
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
        remote=re.fullmatch(r"/remote/([1])",self.path)
        if remote:
            nonce=secrets.token_hex(16)
            page=REMOTE.replace("__SLOT__",remote[1]).replace("__CSRF__",CSRF).replace("__NONCE__",nonce)
            self.send(200,page,nonce=nonce);return
        if self.path!="/" and not re.fullmatch(r"/(shot|frame)/[1]",self.path):
            self.send(404,"Not found");return
        if not LOCK.acquire(blocking=False):
            self.send(503,'Engine busy. <a href="/">Retry</a>');return
        try:
            if self.path.startswith("/frame/"):
                code,data,token=call("GET",self.path,frame=True)
                self.send(code,data,"image/png" if code==200 else "application/json",frame=token);return
            if self.path.startswith("/shot/"):
                code,data=call("GET",self.path)
                self.send(code,data,"image/png" if code==200 else "application/json");return
            code,data=call("GET","/status")
            if code!=200: raise RuntimeError()
            info=json.loads(data)
            page="""<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>COLOSSEUM BROWSER ENGINE</title><style>
:root{color-scheme:dark;font-family:system-ui;background:#10141c;color:#e3e8f0}body{max-width:640px;margin:auto;padding:16px}section{border:1px solid #344052;border-radius:12px;padding:14px;margin:12px 0;background:#1a2230}button,a{display:inline-block;padding:12px;color:#bcd5ff}button{margin:4px;border:1px solid #526681;border-radius:8px;font-size:15px}form{display:inline}small{color:#a7b4c8}</style>
<h2>ONLINE BROWSER / ChatGPT</h2><p>MANUAL CHATGPT CONNECTION / v0.1.0</p><p><a href="/">状態更新</a></p>"""
            for s in info["slots"]:
                i=int(s["slot"])
                if i not in range(1,2): continue
                page+="<section><h3>SLOT "+str(i)+" / "+html.escape(str(s["state"]))+"</h3>"
                page+="<p>Sandbox: "+html.escape(str(s["profile_loads"]))+" / Restarts: "+str(int(s["restarts"]))+"<br>Uptime: "+str(int(s["uptime_s"]))+"s / "+html.escape(str(s["error"]))+"</p>"
                for action in ("start","stop","restart"):
                    page+='<form method="post" action="/'+action+'/'+str(i)+'"><input type="hidden" name="csrf" value="'+CSRF+'"><button>'+action.upper()+'</button></form>'
                if s["state"]=="RUNNING":
                    page+='<p><a href="/remote/'+str(i)+'">REMOTE BROWSER</a> / <a href="/shot/'+str(i)+'">SCREENSHOT</a></p>'
                page+="</section>"
            page+='<p><a href="http://'+HOST.split(":")[0]+':8765/">MANAGER</a></p>'
            self.send(200,page)
        except Exception:
            self.send(503,'Engine unavailable. <a href="/">Retry</a>')
        finally:
            LOCK.release()
    def do_POST(self):
        if not self.allowed(): return
        if re.fullmatch(r"/input/[1]",self.path):
            self.remote_input();return
        if not re.fullmatch(r"/(start|stop|restart)/[1]",self.path):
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

    def remote_input(self):
        if self.headers.get("Origin")!="http://"+HOST:
            self.send(403,"Invalid origin");return
        if not hmac.compare_digest(self.headers.get("X-CSRF-Token","").encode(),CSRF.encode()):
            self.send(403,"Invalid CSRF");return
        if self.headers.get("Content-Type")!="application/json":
            self.send(415,"Invalid content type");return
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=4096: raise ValueError()
            body=self.rfile.read(n)
            data=json.loads(body)
            if not isinstance(data,dict): raise ValueError()
        except Exception:
            self.send(400,"Invalid input");return
        if not LOCK.acquire(blocking=False):
            self.send(409,"Engine busy");return
        try:
            code,data=call("POST",self.path,body=body)
            self.send(code,data,"application/json")
        except Exception:
            self.send(503,"Engine unavailable")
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
