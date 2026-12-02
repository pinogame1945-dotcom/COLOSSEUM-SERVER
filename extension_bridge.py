#!/usr/bin/python3
"""Explicit user-operated extension bridge. No browser launch or remote debugging."""
import json, os, re, socket, socketserver, sqlite3, struct, sys, time
from pathlib import Path
from urllib.parse import urlsplit
SOCK="/run/colosseum-bridge/live.sock"
ORIGIN="chrome-extension://lkkcmjdhcbdjnpkkpnafljcmhjnfimbb/"
MAX=900000
AGENTS={"ChatGPT":{"chatgpt.com","www.chatgpt.com"},"モガドール":{"muse.ai"},"Claude":{"claude.ai"}}
DB=Path.home()/"live-relay.db"
def route(agent,url):
    if not isinstance(url,str) or len(url)>512:return False
    p=urlsplit(url)
    if p.scheme!="https" or p.netloc not in AGENTS.get(agent,set()) or p.query or p.fragment:return False
    patterns={"ChatGPT":r"/(?:|(?:g/[A-Za-z0-9_-]+/)?c/[A-Za-z0-9_-]+/?)",
              "モガドール":r"/thread/(?:new|[A-Za-z0-9-]+/?)",
              "Claude":r"/(?:new|chat/[A-Fa-f0-9-]{36}/?)"}
    return bool(re.fullmatch(patterns[agent],p.path))
def home(url):return urlsplit(url).path in ("/","/thread/new","/new")
class Bridge:
    def __init__(self,db=DB):
        self.db=sqlite3.connect(db)
        self.db.row_factory=sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,agent TEXT NOT NULL,prompt TEXT NOT NULL,state TEXT NOT NULL,url TEXT,marker TEXT,post TEXT,reply_id TEXT,reply TEXT,deadline REAL,detail TEXT,created REAL NOT NULL)""")
        self.db.execute("CREATE TABLE IF NOT EXISTS extension_jobs(id TEXT PRIMARY KEY,tab INTEGER NOT NULL)")
        self.db.execute("UPDATE jobs SET state='UNCERTAIN',detail='bridge restarted; no automatic retry' WHERE state IN ('DRAFTING','DRAFT','WAITING','SENDING')")
        self.db.commit()
        self.seen={}
    def row(self,i):
        r=self.db.execute("SELECT * FROM jobs WHERE id=?",(i,)).fetchone()
        return dict(r) if r else None
    def update(self,i,**kw):
        self.db.execute("UPDATE jobs SET "+",".join(k+"=?" for k in kw)+" WHERE id=?",(*kw.values(),i))
        self.db.commit()
    def state(self):
        return {"ok":True,"mode":"extension","tabs":{a:int(time.monotonic()-self.seen.get(a,-1e9)<300) for a in AGENTS},"jobs":[dict(r) for r in self.db.execute("SELECT id,agent,prompt,state,reply,detail,created FROM jobs ORDER BY created DESC LIMIT 12")]}
    def command(self,d,ext=False):
        op=d.get("op")
        if not ext and op=="state":return self.state()
        if ext:
            a=d.get("agent");u=d.get("url");tab=d.get("tab")
            if a not in AGENTS or not route(a,u) or type(tab)!=int or tab<0:raise ValueError("Unsupported tab")
            self.seen[a]=time.monotonic()
            if op=="ext_jobs":
                rows=self.db.execute("""SELECT j.id,j.agent,j.prompt,j.state,j.url,j.marker,e.tab FROM jobs j LEFT JOIN extension_jobs e ON j.id=e.id WHERE j.agent=? AND j.state='WAITING' AND (e.tab IS NULL OR e.tab=?) ORDER BY j.created DESC LIMIT 1""",(a,tab))
                return {"ok":True,"jobs":[dict(r) for r in rows]}
        elif op not in ("draft","approve","stop"):raise ValueError("Invalid operation")
        i=d.get("id")
        if not isinstance(i,str) or not re.fullmatch("[a-f0-9]{32}",i):raise ValueError("Invalid ID")
        j=self.row(i)
        if not ext and op=="draft":
            a=d.get("agent");p=d.get("text")
            if a not in AGENTS or not isinstance(p,str) or not p.strip() or len(p)>16000:raise ValueError("Invalid prompt")
            if j:
                if (j["agent"],j["prompt"])!=(a,p):raise ValueError("ID reused")
                return self.state()
            if self.db.execute("SELECT 1 FROM jobs WHERE agent=? AND state IN ('DRAFT','WAITING','SENDING','UNCERTAIN','DRAFTING')",(a,)).fetchone():raise ValueError("Resolve existing job first")
            self.db.execute("INSERT INTO jobs(id,agent,prompt,state,created,detail) VALUES(?,?,?,'DRAFT',?,?)",(i,a,p,time.time(),"拡張機能への受渡し許可待ち"))
            self.db.commit()
            return self.state()
        if not j:raise ValueError("Job not found")
        if not ext:
            if op=="approve" and j["state"]=="DRAFT":self.update(i,state="WAITING",detail="許可済み。対象AIタブで拡張機能を開いて下書き入力")
            if op=="stop" and j["state"] in ("DRAFT","WAITING","SENDING","UNCERTAIN","DRAFTING"):self.update(i,state="STOPPED",detail="追跡停止。ブラウザは変更しない")
            return self.state()
        if j["agent"]!=a:raise ValueError("Wrong agent")
        t=self.db.execute("SELECT tab FROM extension_jobs WHERE id=?",(i,)).fetchone()
        if op=="ext_claim":
            if j["state"]!="WAITING" or t:raise ValueError("Already claimed")
            with self.db:
                self.db.execute("INSERT INTO extension_jobs VALUES(?,?)",(i,tab))
                self.db.execute("UPDATE jobs SET state='SENDING',url=?,detail=? WHERE id=?",(u,"下書き入力処理中（送信は手動）",i))
            return {"ok":True,"prompt":j["prompt"]}
        if not t or t["tab"]!=tab:raise ValueError("Wrong tab")
        r=d.get("result")
        if not isinstance(r,dict):raise ValueError("Invalid result")
        if op=="ext_draft":
            if j["state"]!="SENDING":raise ValueError("Wrong state")
            marker=r.get("marker")
            if r.get("status")=="filled" and r.get("url")==j["url"]==u and isinstance(marker,str) and len(marker)<=512:
                self.update(i,state="WAITING",marker=marker,detail="下書き入力済み。ブラウザで手動送信し、回答完成後に拡張機能から取り込み")
            else:self.update(i,state="UNCERTAIN",detail="下書き確認失敗。自動再試行なし")
            return {"ok":True}
        if op=="ext_reply":
            if j["state"]!="WAITING" or j["marker"] is None:raise ValueError("Draft not confirmed")
            if not (j["url"]==u or (home(j["url"]) and not home(u) and not j["marker"])):raise ValueError("Thread changed")
            marker=r.get("marker");reply=r.get("reply");rid=r.get("replyId")
            if not (r.get("status")=="ok" and r.get("url")==u and r.get("matched") is True and r.get("complete") is True and r.get("busy") is False and isinstance(marker,str) and 0<len(marker)<=512 and marker!=j["marker"] and isinstance(rid,str) and 0<len(rid)<=512 and rid!=marker and isinstance(reply,str) and 0<len(reply)<=64000):raise ValueError("Reply not verified")
            self.update(i,state="COMPLETE",url=u,post=marker,reply_id=rid,reply=reply,detail="ユーザー操作による回答取り込み")
            return {"ok":True}
        raise ValueError("Invalid extension operation")
class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(8)
        try:
            raw=self.rfile.readline(MAX+1)
            if len(raw)>MAX or not raw.endswith(b"\n"):raise ValueError("Invalid request")
            d=json.loads(raw)
            if not isinstance(d,dict):raise ValueError("Invalid request")
            _,uid,_=struct.unpack("3i",self.connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i")))
            ext=str(d.get("op","")).startswith("ext_")
            if ext and uid!=os.getuid():raise ValueError("Extension peer rejected")
            r=self.server.bridge.command(d,ext)
        except ValueError as e:r={"ok":False,"error":str(e)}
        except Exception:r={"ok":False,"error":"Bridge operation failed"}
        try:self.wfile.write(json.dumps(r,ensure_ascii=False).encode()+b"\n")
        except OSError:pass
def server():
    p=Path(SOCK)
    if p.exists():
        if not p.is_socket():raise RuntimeError("Invalid socket")
        p.unlink()
    try:
        with socketserver.UnixStreamServer(SOCK,Handler) as s:
            os.chmod(SOCK,0o660)
            s.bridge=Bridge()
            s.serve_forever()
    finally:p.unlink(missing_ok=True)
def native():
    if len(sys.argv)<2 or sys.argv[1]!=ORIGIN:raise SystemExit("Origin rejected")
    f=sys.stdin.buffer
    header=f.read(4)
    if len(header)!=4:return
    n=struct.unpack("=I",header)[0]
    if not 0<n<=MAX:raise SystemExit("Invalid frame")
    raw=f.read(n)
    if len(raw)!=n:raise SystemExit("Incomplete frame")
    try:
        d=json.loads(raw)
        if not isinstance(d,dict) or d.get("op") not in ("ext_jobs","ext_claim","ext_draft","ext_reply"):raise ValueError("Invalid operation")
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
            s.settimeout(8);s.connect(SOCK)
            s.sendall(json.dumps(d,ensure_ascii=False).encode()+b"\n")
            with s.makefile("rb") as sf:r=json.loads(sf.readline(MAX+1))
    except Exception:r={"ok":False,"error":"Local bridge unavailable or invalid request"}
    data=json.dumps(r,ensure_ascii=False).encode()
    sys.stdout.buffer.write(struct.pack("=I",len(data))+data);sys.stdout.buffer.flush()
def test():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        b=Bridge(Path(tmp)/"test.db");i="a"*32;a="ChatGPT";u="https://chatgpt.com/"
        b.command(dict(op="draft",id=i,agent=a,text="hello"))
        b.command(dict(op="approve",id=i))
        def ext(op,**kw):return b.command(dict(op=op,id=i,agent=a,url=u,tab=1,**kw),True)
        assert len(ext("ext_jobs")["jobs"])==1
        ext("ext_claim")
        try:ext("ext_claim")
        except ValueError:pass
        else:raise AssertionError("duplicate claim")
        ext("ext_draft",result=dict(status="filled",url=u,marker=""))
        u="https://chatgpt.com/c/abc"
        r=dict(status="ok",url=u,marker="post",replyId="reply",reply="answer",matched=True,complete=True,busy=False)
        try:ext("ext_reply",result=dict(r,matched=False))
        except ValueError:pass
        else:raise AssertionError("mismatched reply")
        ext("ext_reply",result=r)
        assert b.row(i)["state"]=="COMPLETE"
        assert not route(a,"https://accounts.google.com/")
        assert not route(a,"https://chatgpt.com.evil/")
        b.db.close()
    print("Extension bridge offline regression PASS")
if __name__=="__main__":
    if sys.argv[1:]==["--server"]:server()
    elif sys.argv[1:]==["--test"]:test()
    else:native()
