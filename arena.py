#!/usr/bin/env python3
"""COLOSSEUM ARENA: authenticated, durable, simulated conversation transport."""
import argparse
import base64
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

DB=Path("/var/lib/colosseum-arena/arena.db")
HOST=""
AUTH=""
CSRF=secrets.token_hex(32)
PORT=8768
AGENTS=("MOCK A","MOCK B","MOCK C")
VERSION="0.3.0"
WAKE=threading.Event()

def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

@contextmanager
def connection():
    c=sqlite3.connect(DB,timeout=5,isolation_level=None)
    c.row_factory=sqlite3.Row
    try:
        yield c
    finally:
        c.close()

def init():
    with connection() as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS control(id INTEGER PRIMARY KEY CHECK(id=1),state TEXT NOT NULL,remaining INTEGER NOT NULL,turn INTEGER NOT NULL,run TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 0);
        INSERT OR IGNORE INTO control VALUES(1,'IDLE',0,0,'',0);
        CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT,run TEXT NOT NULL,speaker TEXT NOT NULL,body TEXT NOT NULL,created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS manual_jobs(id TEXT PRIMARY KEY, prompt TEXT NOT NULL, reply TEXT, state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS manual_one_active ON manual_jobs((1)) WHERE state IN ('DRAFT','SENT');
        """)
        # Never silently resume work after a service restart.
        c.execute("UPDATE control SET state='INTERRUPTED',remaining=0,revision=revision+1 WHERE state='RUNNING'")

def state(c):
    return dict(c.execute("SELECT state,remaining,turn,run,revision FROM control WHERE id=1").fetchone())

def append(c,run,speaker,body):
    c.execute("INSERT INTO messages(run,speaker,body,created) VALUES(?,?,?,?)",(run,speaker,body,stamp()))

def snapshot(after=0):
    with connection() as c:
        c.execute("BEGIN")
        control=state(c)
        rows=[dict(r) for r in c.execute("SELECT * FROM messages WHERE id>? ORDER BY id LIMIT 200",(after,))]
        c.commit()
    return dict(version=VERSION,mode="SIMULATION",control=control,messages=rows)

def command(data):
    kind=data.get("kind")
    req=data.get("request_id")
    if not isinstance(req,str) or not re.fullmatch(r"[a-f0-9]{32}",req): raise ValueError("request_id")
    if kind=="send":
        body=data.get("text")
        turns=data.get("turns")
        if not isinstance(body,str) or not 1<=len(body.strip())<=4000 or type(turns) is not int or not 1<=turns<=6: raise ValueError("Invalid message or turn count")
    elif kind not in ("stop","next"): raise ValueError("Unknown action")
    with connection() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM requests WHERE id=?",(req,)).fetchone():
            c.commit()
            return {"ok":True,"duplicate":True}
        s=state(c)
        if kind=="send":
            if s["state"]=="RUNNING": raise RuntimeError("Already running")
            run=secrets.token_hex(12)
            append(c,run,"YOU",body.strip())
            c.execute("UPDATE control SET state='RUNNING',remaining=?,turn=0,run=?,revision=revision+1 WHERE id=1",(turns,run))
        elif kind=="stop":
            if s["state"]=="RUNNING":
                c.execute("UPDATE control SET state='STOPPED',remaining=0,revision=revision+1 WHERE id=1")
                append(c,s["run"],"SYSTEM","Stopped by user")
        elif kind=="next":
            if s["state"] not in ("WAITING","STOPPED","INTERRUPTED") or not s["run"]: raise RuntimeError("No paused run")
            if s["turn"]>=6: raise RuntimeError("Six-turn safety limit reached; start a new run")
            c.execute("UPDATE control SET state='RUNNING',remaining=1,revision=revision+1 WHERE id=1")
        c.execute("INSERT INTO requests VALUES(?)",(req,))
        c.commit()
    WAKE.set()
    return {"ok":True}

def manual_snapshot(job_id=None):
    with connection() as c:
        history=[dict(r) for r in c.execute("SELECT id,state,created,updated,substr(prompt,1,100) AS preview FROM manual_jobs ORDER BY rowid DESC LIMIT 30")]
        if job_id:
            row=c.execute("SELECT * FROM manual_jobs WHERE id=?",(job_id,)).fetchone()
        else:
            row=c.execute("SELECT * FROM manual_jobs ORDER BY CASE WHEN state IN ('DRAFT','SENT') THEN 0 ELSE 1 END,rowid DESC LIMIT 1").fetchone()
        return dict(version=VERSION,mode="MANUAL",job=dict(row) if row else None,history=history)

def manual_command(data):
    kind=data.get("kind")
    job=data.get("id")
    if not isinstance(job,str) or not re.fullmatch(r"[a-f0-9]{32}",job): raise ValueError("Invalid job ID")
    if kind not in ("create","sent","import","cancel"): raise ValueError("Invalid command")
    body=data.get("text")
    if kind in ("create","import"):
        limit=16000 if kind=="create" else 64000
        if not isinstance(body,str) or not body.strip() or len(body)>limit: raise ValueError("Invalid text")
    with connection() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT * FROM manual_jobs WHERE id=?",(job,)).fetchone()
        if kind=="create":
            if row:
                if row["prompt"]!=body: raise RuntimeError("Job ID already used")
            else:
                if c.execute("SELECT 1 FROM manual_jobs WHERE state IN ('DRAFT','SENT')").fetchone(): raise RuntimeError("Finish or cancel active job first")
                t=stamp()
                c.execute("INSERT INTO manual_jobs VALUES(?,?,NULL,'DRAFT',?,?)",(job,body,t,t))
        else:
            if not row: raise RuntimeError("Job not found")
            old=row["state"]
            if kind=="sent":
                if old not in ("DRAFT","SENT"): raise RuntimeError("Job not awaiting send")
                c.execute("UPDATE manual_jobs SET state='SENT',updated=? WHERE id=? AND state='DRAFT'",(stamp(),job))
            elif kind=="import":
                if old=="IMPORTED" and row["reply"]==body: pass
                elif old!="SENT": raise RuntimeError("Confirm manual send first")
                else: c.execute("UPDATE manual_jobs SET state='IMPORTED',reply=?,updated=? WHERE id=?",(body,stamp(),job))
            elif kind=="cancel":
                if old not in ("DRAFT","SENT","CANCELLED"): raise RuntimeError("Completed job cannot be cancelled")
                c.execute("UPDATE manual_jobs SET state='CANCELLED',updated=? WHERE id=? AND state IN ('DRAFT','SENT')",(stamp(),job))
        c.commit()
    return {"ok":True,"id":job}

def mock_reply(agent,seed,turn):
    return "[模擬応答 / 実際のAIではない] "+agent+" / turn "+str(turn+1)+" / 受信: "+seed[:240]

def step():
    with connection() as c:
        s=state(c)
        if s["state"]!="RUNNING": return False
        seed=c.execute("SELECT body FROM messages WHERE run=? AND speaker='YOU' ORDER BY id LIMIT 1",(s["run"],)).fetchone()[0]
    agent=AGENTS[s["turn"]%len(AGENTS)]
    time.sleep(.7)
    body=mock_reply(agent,seed,s["turn"])
    with connection() as c:
        c.execute("BEGIN IMMEDIATE")
        current=state(c)
        if current!=s:
            c.rollback()
            return False
        append(c,s["run"],agent,body)
        left=s["remaining"]-1
        turn=s["turn"]+1
        mode="RUNNING" if left>0 and turn<6 else ("COMPLETE" if turn>=6 else "WAITING")
        c.execute("UPDATE control SET state=?,remaining=?,turn=?,revision=revision+1 WHERE id=1",(mode,max(0,left) if mode=="RUNNING" else 0,turn))
        c.commit()
    return True

def worker():
    while True:
        try:
            if step(): continue
        except Exception:
            # Do not continue a failed run automatically.
            try:
                with connection() as c:
                    c.execute("UPDATE control SET state='INTERRUPTED',remaining=0 WHERE state='RUNNING'")
            except Exception: pass
        WAKE.wait(1)
        WAKE.clear()

PAGE = """<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>COLOSSEUM ARENA</title><style>
:root{color-scheme:dark;font:16px system-ui;background:#10141c;color:#e3e8f0}body{margin:0 auto;max-width:720px;padding:12px}h2{margin:8px 0}a{color:#9cbff9}#chat{height:48vh;overflow:auto;border:1px solid #344052;border-radius:12px;padding:8px;background:#151c27}.msg{padding:10px;margin:8px 0;border-radius:10px;background:#202b3b;white-space:pre-wrap;overflow-wrap:anywhere}.you{background:#253e55}.system{background:#382f31}.who{font-size:12px;color:#a7b4c8;margin-bottom:6px}textarea{width:100%;box-sizing:border-box;min-height:74px;resize:vertical}button,select,textarea{font:inherit;color:inherit;background:#202b3b;border:1px solid #526681;border-radius:8px;padding:10px}button{margin:4px}#send{background:#285478}#stop{background:#693e42}#state,#notice{font-size:13px;color:#a7b4c8;min-height:20px}.controls{display:flex;flex-wrap:wrap;align-items:center}
</style><body><h2>COLOSSEUM ARENA</h2><p>v0.3.0 / SIMULATION — 模擬AI</p><p><a href="/manual">ChatGPT / 手動連携</a></p><div id="state">接続中</div><div id="chat" role="log"></div>
<textarea id="text" maxlength="4000" placeholder="議題・メッセージを入力"></textarea>
<div class="controls"><label>自動応答数 <select id="turns"><option>1</option><option selected>3</option><option>6</option></select></label><button id="send">送信</button><button id="next">次の1発言</button><button id="stop">STOP</button></div><div id="notice" role="status"></div>
<p><a href="/">再接続</a></p>
<script nonce="__NONCE__">
const csrf="__CSRF__",el=id=>document.getElementById(id),chat=el('chat');
let cursor=0,polling=false,sending=false,pending=null;
const reqId=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
function render(m){
 const d=document.createElement('div');d.className='msg '+(m.speaker==='YOU'?'you':m.speaker==='SYSTEM'?'system':'');
 const h=document.createElement('div');h.className='who';h.textContent=m.speaker+' / '+new Date(m.created).toLocaleTimeString();
 const b=document.createElement('div');b.textContent=m.body;d.append(h,b);chat.append(d);
 while(chat.children.length>300)chat.firstChild.remove();
}
async function poll(){
 if(polling)return;polling=true;
 try{
 const r=await fetch('/api/state?after='+cursor,{cache:'no-store'});if(!r.ok)throw Error('HTTP '+r.status);
 const s=await r.json(),near=chat.scrollHeight-chat.scrollTop-chat.clientHeight<80;
 for(const m of s.messages){if(m.id>cursor){render(m);cursor=m.id;}}
 if(near)chat.scrollTop=chat.scrollHeight;
 el('state').textContent='ONLINE / '+s.control.state+' / turn '+s.control.turn+' / 残り '+s.control.remaining;
 el('send').disabled=s.control.state==='RUNNING';el('next').disabled=!['WAITING','STOPPED','INTERRUPTED'].includes(s.control.state)||s.control.turn>=6;
 }catch(e){el('state').textContent='OFFLINE / 再接続中';}
 finally{polling=false;setTimeout(poll,800);}
}
async function command(kind){
 if(sending)return;
 const text=el('text').value,turns=Number(el('turns').value);
 if(kind==='send'&&!text.trim())return;
 // Retry identical commands with the same request ID after an uncertain network failure.
 const key=JSON.stringify([kind,kind==='send'?text:'',kind==='send'?turns:0]);
 if(!pending||pending.key!==key)pending={key,data:{kind,text,turns,request_id:reqId()}};
 sending=true;
 try{
 const r=await fetch('/api/command',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(pending.data)});
 if(!r.ok){if(r.status<500)pending=null;throw Error('HTTP '+r.status);}
 pending=null;if(kind==='send'&&el('text').value===text)el('text').value='';
 el('notice').textContent='受付成功';
 }catch(e){el('notice').textContent='操作失敗 / '+e.message+' / 同じ操作で再試行';}
 finally{sending=false;}
}
el('send').onclick=()=>command('send');el('next').onclick=()=>command('next');el('stop').onclick=()=>command('stop');poll();
</script></body></html>"""

MANUAL_PAGE="""<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ARENA / ChatGPT</title><style>
:root{color-scheme:dark;font:16px system-ui;background:#10141c;color:#e3e8f0}body{max-width:720px;margin:auto;padding:14px}a{color:#9cbff9}section{background:#1a2230;border:1px solid #344052;border-radius:12px;padding:12px;margin:12px 0}textarea,button,select{font:inherit;color:inherit;background:#202b3b;border:1px solid #526681;border-radius:8px;padding:10px;box-sizing:border-box}textarea{width:100%;min-height:110px;resize:vertical}button{margin:5px 3px 5px 0}button:disabled{opacity:.4}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}#notice,#status{color:#a7b4c8;min-height:22px}#prompt{min-height:100px}small{color:#a7b4c8}
</style><body><h2>ARENA / ChatGPT</h2><p>v0.3.0 / DESKTOP CONNECTOR</p><p><a href="__DESKTOP__" target="_blank" rel="noopener noreferrer">ChatGPT遠隔ブラウザを開く</a>　<a href="/">模擬ARENA</a></p>
<p>送信文はVPSのクリップボードへ直接転送できます。ブラウザで送信・回答コピーを行い、ARENAで取り込みます。</p><div id="status">接続中</div>
<section><h3>1. 送信文を登録</h3><textarea id="new" maxlength="16000" placeholder="ChatGPTに送る文章"></textarea><button id="create">登録</button></section>
<section><h3>2. ChatGPTへ送信</h3><small id="jobid"></small><textarea id="prompt" readonly></textarea><button id="copy">端末コピー</button><button id="push">VPSへ転送</button><button id="sent">手動送信済み</button><button id="cancel">中止</button></section>
<section><h3>3. 回答を取り込む</h3><textarea id="reply" maxlength="64000" placeholder="ChatGPTの回答を手動で貼り付け"></textarea><button id="pull">VPSのコピー済み回答を取得</button><button id="import">回答を保存</button><pre id="saved"></pre></section>
<section><h3>履歴（最新30件）</h3><select id="history"><option value="">最新・進行中</option></select><button id="refresh">更新</button></section>
<div id="notice" role="status"></div>
<script nonce="__NONCE__">
const csrf="__CSRF__",el=id=>document.getElementById(id);
let current=null,selected='',busy=false,pending=null;
const reqId=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
const notice=t=>el('notice').textContent=t;
async function load(){
 try{
 const r=await fetch('/api/manual'+(selected?'?id='+selected:''),{cache:'no-store'});
 if(!r.ok)throw Error('HTTP '+r.status);
 const s=await r.json(),j=s.job;
 if(current?.id!==j?.id)el('reply').value='';
 current=j;
 el('status').textContent='ONLINE / '+(j?.state||'IDLE');
 el('jobid').textContent=j?.id||'';
 el('prompt').value=j?.prompt||'';
 el('saved').textContent=j?.state==='IMPORTED'?j.reply:'';
 el('sent').disabled=j?.state!=='DRAFT';
 el('cancel').disabled=!['DRAFT','SENT'].includes(j?.state);
 el('import').disabled=j?.state!=='SENT';
 el('copy').disabled=!j;el('push').disabled=j?.state!=='DRAFT';el('pull').disabled=j?.state!=='SENT';
 el('create').disabled=s.history.some(v=>['DRAFT','SENT'].includes(v.state));
 const h=el('history');h.replaceChildren(new Option('最新・進行中',''));
 for(const v of s.history)h.add(new Option(v.state+' / '+v.preview.slice(0,40),v.id));
 h.value=selected;
 }catch(e){el('status').textContent='OFFLINE / '+e.message;}
}
async function command(kind){
 if(busy)return;
 const text=kind==='create'?el('new').value:kind==='import'?el('reply').value:undefined;
 if((kind==='create'||kind==='import')&&!text?.trim())return;
 const key=JSON.stringify([kind,current?.id,text]);
 if(!pending||pending.key!==key)pending={key,data:{kind,id:kind==='create'?reqId():current?.id,text}};
 busy=true;
 try{
 const r=await fetch('/api/manual',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(pending.data)});
 const data=await r.json();
 if(!r.ok){if(r.status<500)pending=null;throw Error(data.error||'HTTP '+r.status);}
 selected=data.id;pending=null;
 if(kind==='create')el('new').value='';
 if(kind==='import')el('reply').value='';
 notice('保存成功 / '+kind);await load();
 }catch(e){notice('失敗 / '+e.message+' / 同じ操作で再試行');}
 finally{busy=false;}
}
async function clipboard(op){
 if(busy||!current)return;
 if(op==='get'&&!confirm('ブラウザでコピーした内容を取得します。続けますか？'))return;
 busy=true;
 try{
 const r=await fetch('/api/clipboard',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify({op,id:current.id})});
 const data=await r.json();
 if(!r.ok)throw Error(data.error||'HTTP '+r.status);
 if(op==='get'){el('reply').value=data.text;notice('取得成功。内容を確認して保存してください。');}
 else notice('VPSのクリップボードへ転送成功。ブラウザで貼り付けて送信してください。');
 }catch(e){notice('転送失敗 / '+e.message);}
 finally{busy=false;}
}
el('push').onclick=()=>clipboard('put');el('pull').onclick=()=>clipboard('get');
el('copy').onclick=async()=>{
 const f=el('prompt');f.focus();f.select();f.setSelectionRange(0,f.value.length);
 try{if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(f.value);notice('コピー済み');return;}}catch(e){}
 try{if(document.execCommand('copy')){notice('コピー済み');return;}}catch(e){}
 notice('選択済み。端末のコピー操作を使用してください。');
};
for(const k of ['create','sent','import','cancel'])el(k).onclick=()=>command(k);
el('history').onchange=()=>{if(busy)return;selected=el('history').value;load();};
el('refresh').onclick=()=>{if(!busy)load();};load();
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)
    def log_message(self,*args): pass
    def send(self,code,data,kind="application/json",nonce=None,challenge=False):
        if isinstance(data,dict): data=json.dumps(data,ensure_ascii=False).encode()
        if isinstance(data,str): data=data.encode()
        self.send_response(code)
        if challenge: self.send_header("WWW-Authenticate",'Basic realm="COLOSSEUM Arena"')
        csp="default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        if nonce: csp+="; script-src 'nonce-"+nonce+"'; connect-src 'self'"
        for k,v in {"Content-Type":kind,"Content-Length":str(len(data)),"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","X-Frame-Options":"DENY","Referrer-Policy":"same-origin","Content-Security-Policy":csp}.items(): self.send_header(k,v)
        self.end_headers()
        self.wfile.write(data)
    def allowed(self):
        if self.headers.get("Host")!=HOST:
            self.send(403,{"error":"Invalid host"});return False
        if not hmac.compare_digest(self.headers.get("Authorization","").encode(),AUTH.encode()):
            self.send(401,{"error":"Authentication required"},challenge=True);return False
        return True
    def do_GET(self):
        if not self.allowed(): return
        u=urlsplit(self.path)
        if u.path=="/" and not u.query:
            n=secrets.token_hex(16)
            self.send(200,PAGE.replace("__NONCE__",n).replace("__CSRF__",CSRF),"text/html; charset=utf-8",nonce=n)
        elif u.path=="/manual" and not u.query:
            n=secrets.token_hex(16)
            desktop="http://"+HOST.split(":")[0]+":8770/vnc.html"
            page=MANUAL_PAGE.replace("__NONCE__",n).replace("__CSRF__",CSRF).replace("__DESKTOP__",desktop)
            self.send(200,page,"text/html; charset=utf-8",nonce=n)
        elif u.path=="/api/manual":
            try:
                q=parse_qs(u.query,max_num_fields=1)
                job=q.get("id",[None])[0]
                if job is not None and not re.fullmatch(r"[a-f0-9]{32}",job): raise ValueError()
                self.send(200,manual_snapshot(job))
            except ValueError: self.send(400,{"error":"Invalid job ID"})
            except sqlite3.Error: self.send(503,{"error":"Database unavailable"})
        elif u.path=="/api/state":
            try:
                q=parse_qs(u.query,max_num_fields=1)
                a=int(q.get("after",["0"])[0])
                if not 0<=a<2**63-1: raise ValueError()
                self.send(200,snapshot(a))
            except ValueError: self.send(400,{"error":"Invalid cursor"})
            except sqlite3.Error: self.send(503,{"error":"Database unavailable"})
        else: self.send(404,{"error":"Not found"})
    def do_POST(self):
        if not self.allowed(): return
        if self.path not in ("/api/command","/api/manual","/api/clipboard"): self.send(404,{"error":"Not found"});return
        if self.headers.get("Origin")!="http://"+HOST or not hmac.compare_digest(self.headers.get("X-CSRF-Token","").encode(),CSRF.encode()):
            self.send(403,{"error":"Invalid origin or CSRF"});return
        if self.headers.get("Content-Type")!="application/json": self.send(415,{"error":"Invalid content type"});return
        try:
            n=int(self.headers.get("Content-Length","0"))
            limit=800000 if self.path=="/api/manual" else 32768
            if not 0<n<=limit: raise ValueError()
            data=json.loads(self.rfile.read(n))
            if not isinstance(data,dict): raise ValueError()
            if self.path=="/api/clipboard":
                from clipboard_bridge import request
                job=data.get("id")
                if not isinstance(job,str) or not re.fullmatch(r"[a-f0-9]{32}",job): raise ValueError()
                op=data.get("op")
                j=manual_snapshot(job)["job"]
                if not j or (op,j["state"]) not in (("put","DRAFT"),("get","SENT")):
                    raise RuntimeError("Invalid job or state")
                try: result=request(op,j["prompt"] if op=="put" else None)
                except (OSError,ValueError): self.send(503,{"error":"Desktop bridge unavailable"});return
                self.send(200,result)
            else:
                self.send(200,manual_command(data) if self.path=="/api/manual" else command(data))
        except ValueError: self.send(400,{"error":"Invalid command"})
        except RuntimeError as e: self.send(409,{"error":str(e)})
        except sqlite3.Error: self.send(503,{"error":"Database unavailable"})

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
    init()
    threading.Thread(target=worker,daemon=True).start()
    with ThreadingHTTPServer((str(ip),PORT),Handler) as server: server.serve_forever()

if __name__=="__main__": main()
