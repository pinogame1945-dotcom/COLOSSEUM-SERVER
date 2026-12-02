#!/usr/bin/env python3
"""Offline browser lab. Only a built-in loopback fixture; no third-party targets."""
import asyncio
import json
import os
import tempfile
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE = Path("/var/lib/colosseum-browser-lab")
REPORT = STATE / "report.json"
VERSION = "0.1.0"
RESULT = {"version": VERSION, "state": "RUNNING", "tests": [], "samples": [], "scope": "offline loopback fixture only"}
FIXTURE = b"""<!doctype html><meta charset="utf-8"><title>COLOSSEUM LAB</title>
<input id="input"><button id="go">Send</button><output id="reply"></output>
<script>document.querySelector('#go').onclick=()=>{let v=document.querySelector('#input').value;setTimeout(()=>{document.querySelector('#reply').textContent='ACK:'+v},100);};</script>"""

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def save():
    RESULT["updated_at"] = now()
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False, encoding="utf-8") as f:
        path = Path(f.name)
        json.dump(RESULT, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    path.chmod(0o644)
    path.replace(REPORT)

def result(name, ok, detail):
    RESULT["tests"].append(dict(name=name, status="PASS" if ok else "FAIL", detail=detail))
    save()

def cgroup():
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            return Path("/sys/fs/cgroup") / line[3:].lstrip("/")
    raise RuntimeError("cgroup v2 required")

def metrics():
    p = cgroup()
    cpu = dict(line.split() for line in (p/"cpu.stat").read_text().splitlines())
    return dict(memory_mib=round(int((p/"memory.current").read_text())/1048576,1),
                cpu_usec=int(cpu["usage_usec"]), time=time.monotonic())

async def sample(label, seconds):
    start = metrics()
    peak = start["memory_mib"]
    end_at = time.monotonic()+seconds
    while time.monotonic()<end_at:
        await asyncio.sleep(min(0.5, max(0,end_at-time.monotonic())))
        peak=max(peak,metrics()["memory_mib"])
    end=metrics()
    peak=max(peak,end["memory_mib"])
    RESULT["samples"].append(dict(phase=label, duration_s=round(end["time"]-start["time"],2),
        start_mib=start["memory_mib"], peak_mib=peak, end_mib=end["memory_mib"],
        mean_cpu_cores=round((end["cpu_usec"]-start["cpu_usec"])/1e6/max(.001,end["time"]-start["time"]),3)))
    save()

class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/":
            self.send_error(404); return
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length",str(len(FIXTURE)))
        self.end_headers()
        self.wfile.write(FIXTURE)
    def log_message(self,*args):
        pass

async def run(url):
    from playwright.async_api import async_playwright, expect
    from importlib.metadata import version
    RESULT["playwright"] = version("playwright")
    # Only trusted local fixture, in a non-root systemd private network namespace.
    # Chromium sandbox is disabled solely for this isolated offline benchmark.
    args=dict(headless=True, chromium_sandbox=False, timeout=20000)
    async with async_playwright() as p:
        await sample("baseline",2)
        browsers=[]
        async def open_one(index):
            b=await p.chromium.launch(**args)
            browsers.append(b)
            page=await b.new_page()
            await page.goto(url,wait_until="domcontentloaded",timeout=10000)
            await page.locator("#input").fill("slot-"+str(index))
            await page.locator("#go").click()
            await expect(page.locator("#reply")).to_have_text("ACK:slot-"+str(index),timeout=5000)
            return b,page
        try:
            opened=[]
            for total in (1,2,4):
                opened.extend(await asyncio.gather(*(open_one(i) for i in range(len(opened),total))))
                RESULT["chromium"]=opened[0][0].version
                await sample(str(total)+" independent browsers (idle)",5)
                result("parallel_"+str(total),True,str(total)+" independent Chromium instances; DOM ACK verified")
            for _ in range(6):
                await sample("four browsers background soak",10)
                for b,page in opened:
                    assert b.is_connected() and await page.title()=="COLOSSEUM LAB"
            result("background_60s",True,"All four instances retained their pages for 60 seconds without a phone connection")
        finally:
            await asyncio.gather(*(b.close() for b in browsers if b.is_connected()),return_exceptions=True)
        with tempfile.TemporaryDirectory(prefix="profile-",dir=STATE) as profile:
            ctx=await p.chromium.launch_persistent_context(profile,**args)
            try:
                page=ctx.pages[0]
                await page.goto(url)
                await page.evaluate("localStorage.setItem('lab-token','persisted')")
            finally:
                await ctx.close()
            ctx=await p.chromium.launch_persistent_context(profile,**args)
            try:
                page=ctx.pages[0]
                await page.goto(url)
                assert await page.evaluate("localStorage.getItem('lab-token')")=="persisted"
                result("profile_persistence",True,"Local storage retained after full browser restart; same fixture origin")
            finally:
                await ctx.close()
        # Force a renderer crash via the local CDP test endpoint, then recreate the page.
        b=await p.chromium.launch(**args)
        try:
            page=await b.new_page()
            await page.goto(url)
            session=await page.context.new_cdp_session(page)
            crashed=asyncio.Event()
            page.on("crash",lambda _: crashed.set())
            async def crash():
                try:
                    await session.send("Page.crash")
                except Exception:
                    pass
            task=asyncio.create_task(crash())
            try:
                await asyncio.wait_for(crashed.wait(),10)
                await page.close()
                fresh=await b.new_page()
                await fresh.goto(url)
                assert await fresh.title()=="COLOSSEUM LAB"
                result("renderer_recovery",True,"Renderer crash observed; new page loaded")
            finally:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
        finally:
            await b.close()
        b=await p.chromium.launch(**args)
        try:
            session=await b.new_browser_cdp_session()
            disconnected=asyncio.Event()
            b.on("disconnected",lambda _: disconnected.set())
            async def crash_browser():
                try:
                    await session.send("Browser.crash")
                except Exception:
                    pass
            task=asyncio.create_task(crash_browser())
            try:
                await asyncio.wait_for(disconnected.wait(),10)
            finally:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
        finally:
            if b.is_connected():
                await b.close()
        fresh=await p.chromium.launch(**args)
        try:
            page=await fresh.new_page()
            await page.goto(url)
            assert await page.title()=="COLOSSEUM LAB"
            result("browser_recovery",True,"Browser crash detected; fresh instance launched")
        finally:
            await fresh.close()

def finalize():
    service_result=os.environ.get("SERVICE_RESULT","unknown")
    if service_result=="success":
        return
    try:
        data=json.loads(REPORT.read_text())
        if isinstance(data,dict):
            RESULT.update(data)
    except (OSError,ValueError):
        pass
    RESULT["state"]="FAIL"
    result("systemd",False,"Service result: "+service_result)

def main():
    RESULT["started_at"]=now()
    save()
    server=ThreadingHTTPServer(("127.0.0.1",0),FixtureHandler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        asyncio.run(run("http://127.0.0.1:"+str(server.server_port)+"/"))
        RESULT["state"]="PASS"
    except Exception as exc:
        result("suite",False,type(exc).__name__+": "+str(exc)[:1200])
        RESULT["state"]="FAIL"
        raise
    finally:
        server.shutdown()
        server.server_close()
        save()

if __name__=="__main__":
    if sys.argv[1:]==["--finalize"]:
        finalize()
    else:
        main()
