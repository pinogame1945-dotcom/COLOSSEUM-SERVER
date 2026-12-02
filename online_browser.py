#!/usr/bin/env python3
"""Single-slot manual browser connection probe. No automated conversation or extraction."""
import json
import os
import socketserver
import re
import secrets
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

STATE = Path("/var/lib/colosseum-online")
SOCKET = "/run/colosseum-online/control.sock"
URL = "https://chatgpt.com/"
VERSION = "0.1.0"

class Engine:
    def __init__(self, p):
        self.p=p
        self.slots={i:dict(desired=False,ctx=None,page=None,state="STOPPED",loads=None,restarts=0,failures=0,next_retry=0,error="",started=None,width=720,height=720,frame=None) for i in range(1,2)}
    def close(self,s):
        ctx=s["ctx"]
        s["ctx"]=s["page"]=s["frame"]=None
        if ctx:
            try: ctx.close()
            except Exception: pass
    def launch(self,i):
        s=self.slots[i]
        self.close(s)
        s["state"]="STARTING"
        s["loads"]=None
        s["error"]=""
        try:
            ctx=self.p.chromium.launch_persistent_context(
                str(STATE/"profile"), executable_path=os.environ["CHROMIUM_EXECUTABLE"],
                headless=True, chromium_sandbox=True, timeout=18000,
                viewport={"width":s["width"],"height":s["height"]},
                accept_downloads=False, ignore_https_errors=False)
            s["ctx"]=ctx
            page=ctx.pages[0] if ctx.pages else ctx.new_page()
            s["page"]=page
            page.goto("chrome://sandbox/",timeout=5000)
            report=page.locator("body").inner_text(timeout=5000)
            if not re.search(r"Seccomp-BPF sandbox\s+Yes",report) or "You are adequately sandboxed" not in report:
                raise RuntimeError("Sandbox verification failed")
            s["loads"]="SANDBOX PASS"
            # Explicit administrator START initiates one normal page navigation.
            # No site-specific scripts, DOM extraction, auto-send, or challenge handling.
            try:
                page.goto(URL,timeout=15000,wait_until="domcontentloaded")
            except Exception:
                # Leave the ordinary browser error page visible for manual diagnosis.
                s["error"]="Navigation incomplete; inspect browser"
            s.update(state="RUNNING",failures=0,started=time.monotonic())
        except Exception as exc:
            self.failed(s,exc)
            s["desired"]=False
            print("Browser launch failed: "+type(exc).__name__,flush=True)
    def failed(self,s,exc):
        self.close(s)
        s["failures"]+=1
        s["error"]=type(exc).__name__+" (sandbox/startup or browser failure; inspect service log)"
        s["state"]="FAILED"
        s["next_retry"]=time.monotonic()+min(60,2**min(s["failures"],6))
    def action(self,i,action):
        s=self.slots[i]
        if action=="stop":
            s["desired"]=False
            self.close(s)
            s.update(state="STOPPED",error="",failures=0)
        elif action=="start":
            if not s["desired"] or s["state"]!="RUNNING":
                s["desired"]=True
                self.launch(i)
        elif action=="restart":
            s["desired"]=True
            s["restarts"]+=1
            self.launch(i)
        return self.status()
    def tick(self):
        for s in self.slots.values():
            if s["state"]!="RUNNING": continue
            try:
                if not s["ctx"].pages: raise RuntimeError("Browser closed")
            except Exception as exc:
                self.failed(s,exc)
                s["desired"]=False
    def status(self):
        return {"version":VERSION,"scope":"manual browser only","slots":[dict(slot=i,state=s["state"],desired=s["desired"],profile_loads=s["loads"],restarts=s["restarts"],error=s["error"],uptime_s=int(time.monotonic()-s["started"]) if s["state"]=="RUNNING" else 0) for i,s in self.slots.items()]}
    def input(self,i,data):
        s=self.slots[i]
        if s["state"]!="RUNNING": raise ValueError("slot not running")
        page=s["page"]
        kind=data.get("kind")
        if kind not in ("tap","text","key","scroll","resize","tab"):
            raise ValueError("Invalid action")
        if data.get("frame")!=s["frame"] or not s["frame"]:
            raise ValueError("Stale frame")
        def integer(name,lo,hi):
            v=data.get(name)
            if type(v) is not int or not lo<=v<=hi: raise ValueError(name)
            return v
        if kind=="tap":
            x=integer("x",0,s["width"]-1); y=integer("y",0,s["height"]-1)
            page.mouse.click(x,y)
        elif kind=="text":
            v=data.get("text")
            if not isinstance(v,str) or not 1<=len(v)<=500: raise ValueError("text")
            page.keyboard.insert_text(v)
        elif kind=="key":
            key=data.get("key")
            if key not in ("Enter","Backspace","Tab","Escape","ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Home","End"): raise ValueError("key")
            page.keyboard.press(key)
        elif kind=="scroll":
            delta=integer("delta",-1200,1200)
            page.mouse.move(s["width"]//2,s["height"]//2)
            page.mouse.wheel(0,delta)
        elif kind=="tab":
            pages=s["ctx"].pages
            if pages:
                index=pages.index(page) if page in pages else -1
                s["page"]=pages[(index+1)%len(pages)]
                s["page"].set_viewport_size({"width":s["width"],"height":s["height"]})
                s["page"].bring_to_front()
        elif kind=="resize":
            w=integer("width",320,1200); h=integer("height",320,1200)
            page.set_viewport_size({"width":w,"height":h})
            s.update(width=w,height=h)
        s["frame"]=None
        return {"ok":True}

    def screenshot(self,i):
        s=self.slots[i]
        if s["state"]!="RUNNING": raise ValueError("slot not running")
        if s["page"].is_closed():
            pages=s["ctx"].pages
            if not pages: raise ValueError("No open tabs")
            s["page"]=pages[-1]
            s["page"].set_viewport_size({"width":s["width"],"height":s["height"]})
        return s["page"].screenshot(timeout=5000,scale="css")

    def frame(self,i):
        png=self.screenshot(i)
        token=secrets.token_hex(16)
        self.slots[i]["frame"]=token
        return png,token

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def setup(self):
        super().setup()
        self.connection.settimeout(5)
    def send(self,code,data,kind="application/json",frame=None):
        if isinstance(data,dict): data=json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type",kind)
        self.send_header("Content-Length",str(len(data)))
        if frame: self.send_header("X-Frame-Token",frame)
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        e=self.server.engine
        if self.path=="/status": self.send(200,e.status()); return
        match=re.fullmatch(r"/frame/([1])",self.path)
        if match:
            try:
                png,token=e.frame(int(match[1]))
                self.send(200,png,"image/png",frame=token)
            except Exception: self.send(409,{"error":"Frame unavailable"})
            return
        for i in range(1,2):
            if self.path=="/shot/"+str(i):
                try: self.send(200,e.screenshot(i),"image/png")
                except Exception: self.send(409,{"error":"Screenshot unavailable"})
                return
        self.send(404,{"error":"Not found"})
    def do_POST(self):
        match=re.fullmatch(r"/input/([1])",self.path)
        if match:
            try:
                n=int(self.headers.get("Content-Length","0"))
                if not 0<n<=4096 or self.headers.get("Content-Type")!="application/json": raise ValueError()
                data=json.loads(self.rfile.read(n))
                if not isinstance(data,dict): raise ValueError()
                self.send(200,self.server.engine.input(int(match[1]),data))
            except ValueError: self.send(409,{"error":"Invalid input or stale frame"})
            except Exception: self.send(503,{"error":"Input failed"})
            return
        if self.headers.get("Content-Length","0")!="0":
            self.send(400,{"error":"No body allowed"}); return
        for i in range(1,2):
            for a in ("start","stop","restart"):
                if self.path=="/"+a+"/"+str(i):
                    self.send(200,self.server.engine.action(i,a)); return
        self.send(404,{"error":"Not found"})

class Server(socketserver.UnixStreamServer):
    timeout=1

def main():
    with sync_playwright() as p:
        engine=Engine(p)
        try:
            Path(SOCKET).unlink(missing_ok=True)
            with Server(SOCKET,Handler) as server:
                os.chmod(SOCKET,0o660)
                server.engine=engine
                next_tick=0
                while True:
                    server.handle_request()
                    if time.monotonic()>=next_tick:
                        engine.tick()
                        next_tick=time.monotonic()+3
        finally:
            for s in engine.slots.values(): engine.close(s)
            Path(SOCKET).unlink(missing_ok=True)

if __name__=="__main__": main()
