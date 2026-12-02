#!/usr/bin/env python3
"""Local, bounded, user-approved browser relay. No authentication automation."""
import json, os, re, socket, socketserver, sqlite3, time
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

SOCK="/run/colosseum-bridge/live.sock"
MAX=900000
AGENTS={"ChatGPT":{"chatgpt.com","www.chatgpt.com"},"モガドール":{"muse.ai"},"Claude":{"claude.ai"}}
JS=Path(__file__).with_name("live_adapters.js").read_text()
DB=Path.home()/"live-relay.db"

def call(data):
    raw=json.dumps(data,ensure_ascii=False).encode()+b"\n"
    if len(raw)>MAX: raise ValueError("Request too large")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(12)
        s.connect(SOCK)
        s.sendall(raw)
        with s.makefile("rb") as f:
            return json.loads(f.readline(MAX+1))

class Relay:
    def __init__(self,ctx):
        self.ctx=ctx
        self.db=sqlite3.connect(DB)
        self.db.row_factory=sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, agent TEXT NOT NULL, prompt TEXT NOT NULL, state TEXT NOT NULL,
            url TEXT, marker TEXT, post TEXT, reply_id TEXT, reply TEXT,
            deadline REAL, detail TEXT, created REAL NOT NULL)""")
        self.db.execute("UPDATE jobs SET state='UNCERTAIN',detail='browser restarted; no automatic resend' WHERE state IN ('DRAFTING','DRAFT','SENDING','WAITING')")
        self.db.commit()
        self.pages={}
        self.candidates={}
    def row(self,id):
        r=self.db.execute("SELECT * FROM jobs WHERE id=?",(id,)).fetchone()
        return dict(r) if r else None
    def change(self,id,**fields):
        self.db.execute("UPDATE jobs SET "+",".join(k+"=?" for k in fields)+" WHERE id=?",(*fields.values(),id))
        self.db.commit()
    def matching(self,agent):
        return [p for p in self.ctx.pages if urlsplit(p.url).scheme=="https" and urlsplit(p.url).hostname in AGENTS[agent]]
    def run(self,page,**args):
        return page.evaluate(JS,args)
    def state(self):
        # Do not return browser URLs, raw page contents or other tabs.
        tabs={a:len(self.matching(a)) for a in AGENTS}
        rows=[dict(r) for r in self.db.execute("SELECT id,agent,prompt,state,reply,detail,created FROM jobs ORDER BY created DESC LIMIT 12")]
        return {"ok":True,"tabs":tabs,"jobs":rows}
    def command(self,d):
        op=d.get("op")
        if op=="ping":return {"ok":True}
        if op=="state":return self.state()
        id=d.get("id")
        if not isinstance(id,str) or not re.fullmatch("[a-f0-9]{32}",id):raise ValueError("Invalid request ID")
        j=self.row(id)
        if op=="draft":
            a=d.get("agent");body=d.get("text")
            if a not in AGENTS or not isinstance(body,str) or not body.strip() or len(body)>16000:raise ValueError("Invalid prompt")
            if j:
                if (j["agent"],j["prompt"])!=(a,body):raise ValueError("ID reused")
                return self.state()
            if self.db.execute("SELECT 1 FROM jobs WHERE agent=? AND state IN ('DRAFTING','DRAFT','SENDING','WAITING','UNCERTAIN')",(a,)).fetchone():raise ValueError("Resolve existing job for this AI first")
            tabs=self.matching(a)
            if len(tabs)!=1:raise ValueError("Open exactly one tab for "+a+" in noVNC")
            p=tabs[0]
            self.db.execute("INSERT INTO jobs(id,agent,prompt,state,created) VALUES(?,?,?,'DRAFTING',?)",(id,a,body,time.time()))
            self.db.commit()
            try:
                r=self.run(p,agent=a,op="draft",body=body)
                if r.get("status")=="filled":
                    self.pages[id]=p
                    self.change(id,state="DRAFT",url=r["url"],marker=r["marker"],detail="draft verified; awaiting approval")
                else:
                    self.change(id,state="UNCERTAIN" if r.get("status")=="verify_pending" else "BLOCKED",detail=r.get("status","unknown"))
            except Exception:
                self.change(id,state="UNCERTAIN",detail="draft result unknown; inspect browser")
            return self.state()
        if not j:raise ValueError("Job not found")
        if op=="stop":
            if j["state"] in ("DRAFT","DRAFTING","WAITING","SENDING","UNCERTAIN"):
                self.change(id,state="STOPPED",detail="tracking stopped; browser draft/generation is not changed")
                self.pages.pop(id,None);self.candidates.pop(id,None)
            return self.state()
        if op!="approve":raise ValueError("Invalid operation")
        if j["state"] in ("SENDING","WAITING","COMPLETE","UNCERTAIN","STOPPED"):return self.state()
        if j["state"]!="DRAFT":raise ValueError("Not awaiting approval")
        p=self.pages.get(id)
        if not p or p.is_closed() or self.matching(j["agent"])!=[p]:
            self.change(id,state="UNCERTAIN",detail="tab changed");return self.state()
        # Record intent before the one permitted mutation; never retry a click.
        self.change(id,state="SENDING",deadline=time.time()+300)
        try:
            r=self.run(p,agent=j["agent"],op="approve",body=j["prompt"],expectedUrl=j["url"],baseline=j["marker"])
            if r.get("status")=="sent_click":
                self.change(id,state="WAITING",detail="click issued; verifying post")
            else:
                self.change(id,state="BLOCKED",detail=r.get("status","unknown"))
        except Exception:
            self.change(id,state="UNCERTAIN",detail="send result unknown; no retry")
        return self.state()
    def observe(self):
        jobs=[dict(r) for r in self.db.execute("SELECT * FROM jobs WHERE state='WAITING'")]
        for j in jobs:
            id=j["id"];p=self.pages.get(id)
            if time.time()>j["deadline"]:
                self.change(id,state="UNCERTAIN",detail="timeout; no automatic resend");continue
            if not p or p.is_closed() or self.matching(j["agent"])!=[p]:
                self.change(id,state="UNCERTAIN",detail="tab closed or changed");continue
            try:r=self.run(p,agent=j["agent"],op="observe",body=j["prompt"],baseline=j["marker"])
            except Exception:continue
            if r.get("status") in ("origin","route_not_supported","artifact_not_supported","response_ambiguous"):
                self.change(id,state="UNCERTAIN",detail=r["status"]);continue
            if r.get("status")!="ok":continue
            if j["url"]!=r["url"]:
                # Only allow verified first navigation from the provider's new-chat screen.
                old=urlsplit(j["url"]).path
                if j["marker"] or j["post"] or old not in ("/","/thread/new","/new") or r["home"]:
                    self.change(id,state="UNCERTAIN",detail="thread changed");continue
                if not r["matched"] or not r["marker"]:continue
                self.change(id,url=r["url"])
            if not r["marker"] or r["marker"]==j["marker"]:continue
            if not r["matched"] or (j["post"] and j["post"]!=r["marker"]):
                self.change(id,state="UNCERTAIN",detail="unexpected post; no reply imported");continue
            if not j["post"]:
                self.change(id,post=r["marker"],detail="post confirmed; awaiting reply")
            if r["busy"] or not r["complete"] or not r["replyId"] or not r["reply"]:
                self.candidates.pop(id,None);continue
            if r["replyId"]==r["marker"]:continue
            if len(r["reply"])>64000:
                self.change(id,state="UNCERTAIN",detail="reply exceeds 64000 characters");continue
            # Require stable identity and content across two separate observations.
            candidate=(r["replyId"],r["reply"])
            if self.candidates.get(id)!=candidate:
                self.candidates[id]=candidate;continue
            self.change(id,state="COMPLETE",reply_id=r["replyId"],reply=r["reply"],detail="matching post and response confirmed")
            self.pages.pop(id,None);self.candidates.pop(id,None)

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(8)
        try:
            raw=self.rfile.readline(MAX+1)
            if len(raw)>MAX or not raw.endswith(b"\n"):raise ValueError("Invalid request")
            d=json.loads(raw)
            if not isinstance(d,dict):raise ValueError("Invalid request")
            r=self.server.relay.command(d)
        except ValueError as e:r={"ok":False,"error":str(e)}
        except Exception:r={"ok":False,"error":"Browser operation failed; inspect state"}
        try:self.wfile.write(json.dumps(r,ensure_ascii=False).encode()+b"\n")
        except OSError:pass

def wait_context(ctx):
    """Pump Playwright events without depending on any individual renderer."""
    try:
        ctx.wait_for_event("close",timeout=50)
    except PlaywrightTimeoutError:
        return True
    return False

def watch_page(page):
    # Do not log URLs, conversation contents or authentication data.
    page.on("crash",lambda *_: print("DESKTOP: individual page crashed; no automatic reload",flush=True))

def main():
    path=Path(SOCK)
    if path.exists():
        if not path.is_socket():raise RuntimeError("Invalid socket")
        path.unlink()
    with sync_playwright() as pw:
        ctx=pw.chromium.launch_persistent_context(str(Path.home()/"profile"),
            executable_path=os.environ["CHROMIUM_EXECUTABLE"],headless=False,
            chromium_sandbox=True,no_viewport=True, args=["--restore-last-session"])
        try:
            ctx.set_default_timeout(5000)
            gate=ctx.new_page()
            try:
                gate.goto("chrome://sandbox/",wait_until="domcontentloaded",timeout=10000)
                report=gate.locator("body").inner_text(timeout=5000)
                if not re.search(r"Seccomp-BPF sandbox\s+Yes",report,re.I) or "adequately sandboxed" not in report.lower():
                    raise RuntimeError("Chromium sandbox check failed")
            finally:
                gate.close()
            with socketserver.UnixStreamServer(SOCK,Handler) as server:
                os.chmod(SOCK,0o660)
                server.timeout=.5
                server.relay=Relay(ctx)
                for page in ctx.pages:
                    watch_page(page)
                ctx.on("page",watch_page)
                last=0
                while True:
                    server.handle_request()
                    if time.monotonic()-last>=2:
                        server.relay.observe();last=time.monotonic()
                    if not wait_context(ctx):
                        raise RuntimeError("Browser context closed")
        finally:
            ctx.close()
            path.unlink(missing_ok=True)

if __name__=="__main__":main()
