"""Offline regression of explicit approval and receipt matching."""
import sys,types,tempfile
from pathlib import Path
pw=types.ModuleType("playwright")
pw.sync_api=types.ModuleType("playwright.sync_api")
pw.sync_api.sync_playwright=lambda:None
pw.sync_api.TimeoutError=TimeoutError
sys.modules["playwright"]=pw
sys.modules["playwright.sync_api"]=pw.sync_api
import live_browser as b

class Page:
    def __init__(self,url):
        self.url=url
        self.clicks=0
        self.drafts=0
        self.result=None
    def is_closed(self):return False
    def evaluate(self,js,args):
        if args["op"]=="draft":
            self.drafts+=1
            return dict(status="filled",url=self.url,marker="old")
        if args["op"]=="approve":
            self.clicks+=1
            assert args["baseline"]=="old"
            assert args["expectedUrl"]==self.url
            return dict(status="sent_click")
        return self.result or dict(status="generating")

class Context:
    def __init__(self,pages):self.pages=pages

def test():
    with tempfile.TemporaryDirectory() as tmp:
        b.DB=Path(tmp)/"live.db"
        g=Page("https://chatgpt.com/c/abc")
        c=Page("https://claude.ai/chat/123")
        ctx=Context([g,c])
        a=b.Relay(ctx)
        i="a"*32
        def draft(id=i,agent="ChatGPT",text="日本語\nprompt"):
            return a.command(dict(op="draft",id=id,agent=agent,text=text))
        def approve(id=i):return a.command(dict(op="approve",id=id))
        draft();draft()
        assert g.drafts==1 and g.clicks==0
        assert a.row(i)["state"]=="DRAFT"
        try:draft("b"*32)
        except ValueError:pass
        else:raise AssertionError("parallel duplicate accepted")
        draft("c"*32,"Claude")
        assert c.drafts==1 and c.clicks==0
        approve();approve()
        assert g.clicks==1 and a.row(i)["state"]=="WAITING"
        g.result=dict(status="ok",url=g.url,home=False,marker="old",matched=True,busy=False,complete=True,replyId="oldreply",reply="stale")
        a.observe()
        assert a.row(i)["state"]=="WAITING" and a.row(i)["reply"] is None
        answer="回答\n"+"x"*35984
        g.result=dict(status="ok",url=g.url,home=False,marker="new",matched=True,busy=False,complete=True,replyId="reply1",reply=answer)
        a.observe()
        assert a.row(i)["state"]=="WAITING"
        a.observe()
        assert a.row(i)["state"]=="COMPLETE" and a.row(i)["reply"]==answer
        approve()
        assert g.clicks==1
        approve("c"*32)
        c.result=dict(status="ok",url=c.url,home=False,marker="new",matched=False,busy=False,complete=True,replyId="other",reply="wrong")
        a.observe()
        assert a.row("c"*32)["state"]=="UNCERTAIN"
        draft("d"*32);approve("d"*32)
        a.db.close()
        a=b.Relay(ctx)
        assert a.row("d"*32)["state"]=="UNCERTAIN"
        approve("d"*32)
        assert g.clicks==2
        a.command(dict(op="stop",id="d"*32))
        assert a.row("d"*32)["state"]=="STOPPED"
        a.db.close()
    class IdleContext:
        def wait_for_event(self,event,timeout):
            assert event=="close" and timeout==50
            raise TimeoutError()
    class ClosedContext:
        def wait_for_event(self,event,timeout):
            assert event=="close"
            return None
    assert b.wait_context(IdleContext()) is True
    assert b.wait_context(ClosedContext()) is False
    print("Live relay offline regression PASS")
    print("Context lifecycle regression PASS")

if __name__=="__main__":test()
