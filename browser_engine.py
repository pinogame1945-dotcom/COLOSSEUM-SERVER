#!/usr/bin/env python3
"""Four-slot offline browser engine. No external URLs or arbitrary commands."""
import json
import os
import socketserver
import re
import secrets
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

STATE = Path("/var/lib/colosseum-engine")
SOCKET = "/run/colosseum-engine/control.sock"
URL = "http://fixture.invalid/"
FIXTURE = """<!doctype html><meta charset="utf-8"><title>COLOSSEUM ENGINE</title>
<style>body{background:#10141c;color:#e3e8f0;font:20px system-ui;padding:20px;margin:0}input,button{font:inherit;padding:12px;margin:4px;max-width:90%}#reply{overflow-wrap:anywhere}section{margin-top:32px;padding:20px;border:1px solid #62718a;min-height:440px}</style>
<h1>COLOSSEUM / OFFLINE</h1><p id="slot"></p><p id="count"></p>
<input id="input" placeholder="文字入力テスト"><button id="send">SEND</button><p id="reply">ACK: --</p><section>SCROLL TEST / 下へスクロール</section><section id="bottom">BOTTOM / 到達成功</section>
<script>document.querySelector('#send').onclick=()=>document.querySelector('#reply').textContent='ACK: '+document.querySelector('#input').value;document.querySelector('#input').onkeydown=e=>{if(e.key==='Enter')document.querySelector('#send').click()};let n=+(localStorage.getItem('opens')||0)+1;localStorage.setItem('opens',n);document.querySelector('#count').textContent='Profile loads: '+n;</script>"""
VERSION = "0.2.0"

class Engine:
    def __init__(self, p):
        self.p=p
        self.slots={i:dict(desired=False,ctx=None,page=None,state="STOPPED",loads=None,restarts=0,failures=0,next_retry=0,error="",started=None,width=720,height=480,frame=None) for i in range(1,5)}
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
        try:
            ctx=self.p.chromium.launch_persistent_context(str(STATE/("slot-"+str(i))),headless=True,chromium_sandbox=False,timeout=15000,viewport={"width":s["width"],"height":s["height"]},service_workers="block")
            s["ctx"]=ctx
            def route(r):
                if r.request.url==URL and r.request.is_navigation_request():
                    r.fulfill(status=200,content_type="text/html; charset=utf-8",body=FIXTURE)
                else:
                    r.abort()
            ctx.route("**/*",route)
            page=ctx.pages[0] if ctx.pages else ctx.new_page()
            s["page"]=page
            page.goto(URL,timeout=5000,wait_until="domcontentloaded")
            page.locator("#slot").evaluate("(e,i)=>e.textContent='Slot '+i",i)
            s["loads"]=int(page.evaluate("localStorage.getItem('opens')"))
            s.update(state="RUNNING",error="",failures=0,started=time.monotonic())
        except Exception as exc:
            self.failed(s,exc)
    def failed(self,s,exc):
        self.close(s)
        s["failures"]+=1
        s["error"]=type(exc).__name__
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
        for i,s in self.slots.items():
            if not s["desired"]: continue
            if s["state"]=="RUNNING":
                try:
                    if s["page"].is_closed() or s["page"].locator("title").text_content(timeout=1200)!="COLOSSEUM ENGINE":
                        raise RuntimeError("fixture unavailable")
                except Exception as exc:
                    self.failed(s,exc)
            elif time.monotonic()>=s["next_retry"]:
                s["restarts"]+=1
                self.launch(i)
    def status(self):
        return {"version":VERSION,"scope":"offline fixture only","slots":[dict(slot=i,state=s["state"],desired=s["desired"],profile_loads=s["loads"],restarts=s["restarts"],error=s["error"],uptime_s=int(time.monotonic()-s["started"]) if s["state"]=="RUNNING" else 0) for i,s in self.slots.items()]}
    def input(self,i,data):
        s=self.slots[i]
        if s["state"]!="RUNNING": raise ValueError("slot not running")
        page=s["page"]
        kind=data.get("kind")
        if kind not in ("tap","text","key","scroll","resize"):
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
        elif kind=="resize":
            w=integer("width",320,1200); h=integer("height",320,1200)
            page.set_viewport_size({"width":w,"height":h})
            s.update(width=w,height=h)
        s["frame"]=None
        return {"ok":True}

    def screenshot(self,i):
        s=self.slots[i]
        if s["state"]!="RUNNING": raise ValueError("slot not running")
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
        match=re.fullmatch(r"/frame/([1-4])",self.path)
        if match:
            try:
                png,token=e.frame(int(match[1]))
                self.send(200,png,"image/png",frame=token)
            except Exception: self.send(409,{"error":"Frame unavailable"})
            return
        for i in range(1,5):
            if self.path=="/shot/"+str(i):
                try: self.send(200,e.screenshot(i),"image/png")
                except Exception: self.send(409,{"error":"Screenshot unavailable"})
                return
        self.send(404,{"error":"Not found"})
    def do_POST(self):
        match=re.fullmatch(r"/input/([1-4])",self.path)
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
        for i in range(1,5):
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
