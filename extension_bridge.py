#!/usr/bin/python3
"""Explicit user-operated extension bridge. No browser launch or remote debugging."""
import hashlib, json, os, re, socket, socketserver, sqlite3, struct, sys, time
from pathlib import Path
from urllib.parse import urlsplit
SOCK="/run/colosseum-bridge/live.sock"
ORIGIN="chrome-extension://lkkcmjdhcbdjnpkkpnafljcmhjnfimbb/"
MAX=900000
AGENTS={"ChatGPT":{"chatgpt.com","www.chatgpt.com"},"モガドール":{"muse.ai"},"Claude":{"claude.ai"}}
DB=Path.home()/"live-relay.db"
NEW_URL={"ChatGPT":"https://chatgpt.com/","モガドール":"https://muse.ai/thread/new","Claude":"https://claude.ai/new"}
def route(agent,url):
    if not isinstance(url,str) or len(url)>512:return False
    p=urlsplit(url)
    if p.scheme!="https" or p.netloc not in AGENTS.get(agent,set()) or p.query or p.fragment:return False
    patterns={"ChatGPT":r"/(?:|(?:g/[A-Za-z0-9_-]+/)?c/[A-Za-z0-9_-]+/?)",
              "モガドール":r"/thread/(?:new|[A-Za-z0-9-]+/?)",
              "Claude":r"/(?:new|chat/[A-Fa-f0-9-]{36}/?)"}
    return bool(re.fullmatch(patterns[agent],p.path))
def home(url):return urlsplit(url).path.rstrip("/") in ("","/thread/new","/new")

# Conversation policy ported from COLOSSEUM ConversationFlow.java / MentionRouting.java.
# The transport and the saved history are independent of the speaking order.
def mentions(text, order, who):
    lines=text.strip().splitlines()
    if not lines:return [],None
    last=lines[-1].strip()
    if not re.fullmatch(r"(?i)@(?:ChatGPT|モガドール|Muse|Grok|DeepSeek|Claude|ALL|YOU|STOP)(?:[ \t　]+@(?:ChatGPT|モガドール|Muse|Grok|DeepSeek|Claude|ALL|YOU|STOP))*",last):
        return [],None
    if sum(l.strip().startswith(("```","~~~")) for l in lines[:-1])%2:return [],None
    tokens={x[1:].casefold() for x in last.split()}
    if "stop" in tokens:return [],"STOP"
    if "muse" in tokens:tokens.add("モガドール")
    pos=order.index(who)
    rotated=order[pos+1:]+order[:pos]
    return [a for a in rotated if "all" in tokens or a.casefold() in tokens],("YOU" if "you" in tokens else None)

def conversation_plan(order,replies):
    """Replay completed responses; one normal cursor and one directed exchange."""
    normal=order[0];owner=None;pending=[];answers=[];source=None;ask=False
    latest=None
    for event in replies:
        who=event["agent"];key=event["id"];latest=key
        targets,control=mentions(event["reply"],order,who)
        if control=="STOP":return dict(status="stopped",detail="@STOP")
        if pending:
            # A directed recipient replies only to its requester; no nested exchange.
            if who not in pending:return dict(status="stopped",detail="旧輪番。新しい発言から開始してください")
            pending.remove(who)
            answers.append(key)
            if not pending and ask:return dict(status="stopped",detail="@YOU")
            continue
        if owner is not None:
            if who!=owner:return dict(status="stopped",detail="旧輪番。新しい発言から開始してください")
            owner=None;answers=[];source=None;ask=False
        else:
            normal=order[(order.index(who)+1)%len(order)]
        if targets:
            owner=who;pending=targets;source=key;ask=control=="YOU"
        elif control=="YOU":return dict(status="stopped",detail="@YOU")
    if pending:return dict(status="ready",agent=pending[0],kind="mention",keys=[source])
    if owner is not None:return dict(status="ready",agent=owner,kind="return",keys=answers)
    return dict(status="ready",agent=normal,kind="round",keys=[latest] if latest else [])

LEGACY_RULES="次の発言先または停止条件を指定する場合は、回答末尾の独立した1行にメンションを書いてください。複数は空白区切り、@ALL は自分以外の全参加AI。メンションなしは通常順。本文中の言及は宛先指定になりません。\n人間の判断・回答が必要なら末尾に @YOU と書くと自動中継が停止し、YOUの発言待ちになります。@YOU @Claude のように併記した場合は指定AIの回答を得てから停止します。\n議論・作業が完了し、追加回答が不要なら結論を述べた後、末尾に @STOP と書いてください。アプリが自動中継を終了します。@STOP は他のメンションより優先されます。@ALL は人間を含みません。\n通常は固定順の輪番です。指名されたAIは指名元にのみ回答し、第三者へのメンションは配送を発生させません。複数指名は全員の回答を揃えて指名元へ一括返却します。指名元のメンションなし発言で元の輪番に戻ります。\n未共有履歴とYOUの途中発言を含め、会話全体を踏まえて発言してください。他AIの役を演じず、YOUの指示を優先してください。不要な反復を避けてください。\n本文はプレーンテキストで書き、コードブロック、Markdown表、数式表示、特殊ウィジェットを使わないでください。URLはそのまま記載し、コードや構造化データは共通Dropboxのファイルで共有してください。\n\n"
def legacy_rules(order):
    return "【COLOSSEUM 共通通信規約】\n参加者: YOU（人間） / "+" / ".join("@"+a for a in order)+"\n"+LEGACY_RULES

class Bridge:
    def __init__(self,db=DB):
        self.db=sqlite3.connect(db)
        self.db.row_factory=sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,agent TEXT NOT NULL,prompt TEXT NOT NULL,state TEXT NOT NULL,url TEXT,marker TEXT,post TEXT,reply_id TEXT,reply TEXT,deadline REAL,detail TEXT,created REAL NOT NULL)""")
        self.db.execute("CREATE TABLE IF NOT EXISTS extension_jobs(id TEXT PRIMARY KEY,tab INTEGER NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS conversation_catalog(id TEXT PRIMARY KEY,agent TEXT NOT NULL,url TEXT NOT NULL,created REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS conversation_jobs(id TEXT PRIMARY KEY,conversation TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS conversation_current(agent TEXT PRIMARY KEY,conversation TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS rooms(id TEXT PRIMARY KEY,title TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS room_members(room TEXT NOT NULL,agent TEXT NOT NULL,url TEXT,PRIMARY KEY(room,agent))")
        self.db.execute("CREATE TABLE IF NOT EXISTS room_batches(id TEXT PRIMARY KEY,room TEXT NOT NULL,prompt TEXT NOT NULL,targets TEXT NOT NULL,created REAL NOT NULL)")
        self.db.execute("CREATE INDEX IF NOT EXISTS room_batches_room ON room_batches(room,created)")
        self.db.execute("CREATE TABLE IF NOT EXISTS room_jobs(id TEXT PRIMARY KEY,batch TEXT NOT NULL,room TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS room_rounds(room TEXT PRIMARY KEY,seed TEXT NOT NULL,last TEXT NOT NULL,turn INTEGER NOT NULL,stopped INTEGER NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS round_turns(batch TEXT PRIMARY KEY,seed TEXT NOT NULL,turn INTEGER NOT NULL)")
        self.db.execute("UPDATE jobs SET state='UNCERTAIN',detail='bridge restarted; no automatic resend' WHERE state IN ('DRAFTING','DRAFT','WAITING','SENDING','QUEUED','READY')")
        self.db.commit()
        self.epoch=None;self.seen=0;self.tabs={a:[] for a in AGENTS};self.candidates={};self.missing_since={};self.observe_gap_since={};self.navigation={};self.active_room=None;self.auto_limits={}
    def members(self,i):
        return {r["agent"]:r["url"] for r in self.db.execute("SELECT agent,url FROM room_members WHERE room=?",(i,))}
    def room_ready(self,i,a):
        if i!=self.active_room or self.epoch is None or time.monotonic()-self.seen>=15:return False
        members=self.members(i)
        if a not in members:return False
        n=self.navigation.get(a)
        if n and n.get("room")==i and n["state"]!="COMPLETE":return False
        t=self.tabs[a]
        return len(t)==1 and (t[0]["url"]==members[a] if members[a] else bool(n and n.get("room")==i and n["state"]=="COMPLETE" and n.get("tab")==t[0]["tab"] and t[0]["url"]==n.get("target",NEW_URL[a])))
    def conversation_payload(self,i,target,keys,kind,human=None):
        # The recipient already saw everything sent in its last completed turn.
        # Preserve unshared context and the explicit requests in chronological order.
        last=self.db.execute("SELECT MAX(b.rowid) FROM room_batches b JOIN room_jobs x ON x.batch=b.id JOIN jobs j ON j.id=x.id WHERE b.room=? AND j.agent=? AND j.state='COMPLETE'",(i,target)).fetchone()[0]
        order=[a for a in AGENTS if a in self.members(i)]
        parts=[] if last is not None else [legacy_rules(order)]
        parts.append("【会話履歴・今回の発言】")
        for b in self.db.execute("SELECT b.rowid AS seq,b.id,b.prompt,t.turn FROM room_batches b LEFT JOIN round_turns t ON t.batch=b.id WHERE b.room=? ORDER BY b.rowid",(i,)):
            if b["turn"] is None and (last is None or b["seq"]>last):
                parts.append("[YOU]\n"+b["prompt"])
            for j in self.db.execute("SELECT j.id,j.agent,j.reply FROM jobs j JOIN room_jobs x ON x.id=j.id WHERE x.batch=? AND j.state='COMPLETE' ORDER BY j.created,j.id",(b["id"],)):
                direct=j["id"] in keys
                if not direct and (j["agent"]==target or last is not None and b["seq"]<=last):continue
                if direct:parts.append("【今回の発言要求】")
                parts.append("["+j["agent"]+"]\n"+j["reply"])
        if human is not None:parts.extend(["【今回の発言要求】","[YOU]\n"+human])
        instruction={"mention":"指名元に回答してください。他のAIを指名しても配送先は変わりません。","return":"指名した全員の回答を受け取りました。まとめて一度だけ発言してください。新たな指名がなければ通常の輪番に戻ります。","human":"YOUの明示的な依頼に回答してください。新たなAIへの配送は発生しません。","round":"ここまでの会話全体（YOUの途中発言を含む）を踏まえて、次の発言をしてください。"}
        parts.extend(["【発言指示】",instruction[kind]])
        return "\n\n".join(parts)

    def round_preview(self,i):
        q=self.db.execute("SELECT * FROM room_rounds WHERE room=?",(i,)).fetchone()
        if not q:return dict(status="idle")
        if q["stopped"]:return dict(status="stopped")
        order=[a for a in AGENTS if a in self.members(i)]
        if len(order)<2:return dict(status="idle")
        rows=list(self.db.execute("SELECT j.id,j.agent,j.reply,j.state FROM room_batches b JOIN room_jobs x ON x.batch=b.id JOIN jobs j ON j.id=x.id LEFT JOIN round_turns t ON t.batch=b.id WHERE b.room=? AND (b.id=? OR t.seed=?) ORDER BY b.rowid,j.created,j.id",(i,q["seed"],q["seed"])))
        if not rows:return dict(status="stopped",detail="新しい発言から開始してください")
        if any(j["state"] in ("UNCERTAIN","STOPPED") for j in rows):return dict(status="stopped",detail="回答取得停止。新しい発言から開始できます")
        if any(j["state"]!="COMPLETE" for j in rows):return dict(status="waiting",agent=next(j["agent"] for j in rows if j["state"]!="COMPLETE"),turn=q["turn"]+1)
        plan=conversation_plan(order,[dict(j) for j in rows])
        if plan["status"]!="ready":return plan
        target=plan["agent"]
        if not self.room_ready(i,target):return dict(status="blocked",agent=target,detail="次のAIの会話画面が未接続です")
        body=self.conversation_payload(i,target,plan["keys"],plan["kind"])
        token=hashlib.sha256(json.dumps([i,q["seed"],q["last"],q["turn"],target],ensure_ascii=False).encode()).hexdigest()[:32]
        return dict(status="ready",agent=target,turn=q["turn"]+1,token=token,text=body)
    def room_state(self,i=None,before=None):
        self.expire()
        online=self.epoch is not None and time.monotonic()-self.seen<15
        rooms=[dict(r) for r in self.db.execute("SELECT id,title,created,updated FROM rooms ORDER BY updated DESC,id")]
        result=dict(ok=True,mode="extension-auto",online=online,active_room=self.active_room,rooms=rooms)
        if i is None:return result
        if not isinstance(i,str) or not re.fullmatch("[a-f0-9]{32}",i):raise ValueError("Invalid room")
        room=next((r for r in rooms if r["id"]==i),None)
        if not room:raise ValueError("Room not found")
        m=self.members(i)
        room["members"]=[dict(agent=a,ready=self.room_ready(i,a),confirmed=bool(u),detail=(self.navigation[a]["detail"] if self.navigation.get(a,{}).get("room")==i else "")) for a,u in m.items()]
        if before is not None and (type(before)!=int or before<1):raise ValueError("Invalid history cursor")
        rows=list(self.db.execute("SELECT rowid AS cursor,id,prompt,targets,created FROM room_batches WHERE room=? AND rowid<? ORDER BY rowid DESC LIMIT 6",(i,before or 2**63-1)))
        history=[]
        for b in reversed(rows[:5]):
            x=dict(b);x["targets"]=json.loads(x["targets"])
            t=self.db.execute("SELECT turn FROM round_turns WHERE batch=?",(b["id"],)).fetchone()
            x["round_turn"]=t["turn"] if t else None
            x["jobs"]=[dict(j) for j in self.db.execute("SELECT j.id,j.agent,j.state,j.reply,j.detail FROM jobs j JOIN room_jobs r ON r.id=j.id WHERE r.room=? AND r.batch=? ORDER BY j.agent",(i,b["id"]))]
            history.append(x)
        result.update(room=room,history=history,older=rows[4]["cursor"] if len(rows)>5 else None,round=self.round_preview(i))
        return result
    def room_open(self,i):
        m=self.members(i)
        if not m:raise ValueError("Room not found")
        if self.epoch is None or time.monotonic()-self.seen>=15:raise ValueError("ブラウザ未接続。ログイン管理を確認してください")
        if any(len(self.tabs[a])>1 for a in m):raise ValueError("同じAIのタブが複数あります")
        old=self.active_room
        ready={a:self.room_ready(i,a) for a in m}
        self.active_room=i
        if old!=i:
            if old is not None:self.auto_limits.pop(old,None)
            # Room selection is navigation, not a global job lock. End tracking of
            # the old physical tabs before repurposing them; keep all history.
            for j in self.active():
                if j["agent"] in m:self.command(dict(op="stop",id=j["id"]))
        for a,u in m.items():
            if old==i and self.navigation.get(a,{}).get("room")==i and self.navigation[a]["state"] in ("QUEUED","OPENING","LOADING"):continue
            t=self.tabs[a][0] if self.tabs[a] else None
            if old==i and ready[a]:continue
            target=u or NEW_URL[a]
            if t and t["url"]==target:
                # The explicitly selected room is already at the requested route.
                # Do not depend on a redundant navigation acknowledgement.
                self.navigation[a]=dict(room=i,target=target,tab=t["tab"],state="COMPLETE",detail="会話画面を確認済み")
                continue
            # Only explicit room selection grants navigation; never send a message here.
            nav_id=hashlib.sha256((i+a+str(time.time_ns())).encode()).hexdigest()[:32]
            self.navigation[a]=dict(id=nav_id,room=i,target=target,state="QUEUED",tab=t["tab"] if t else None,previous=t["url"] if t else None,deadline=time.time()+45,detail="会話画面を準備中")
        return self.room_state(i)
    def advance_round(self):
        i=self.active_room
        if i not in self.auto_limits:return
        preview=self.round_preview(i)
        if preview["status"] in ("idle","stopped"):
            self.auto_limits.pop(i,None)
            return
        if preview["status"]!="ready":return
        if preview["turn"]>=self.auto_limits[i]:
            self.auto_limits.pop(i,None)
            with self.db:self.db.execute("UPDATE room_rounds SET stopped=1 WHERE room=?",(i,))
            return
        try:self.room_command(dict(op="round_next",room=i,id=preview["token"]),automatic=True)
        except ValueError:
            return

    def room_command(self,d,automatic=False):
        op=d["op"];i=d.get("room")
        if op=="room_list":return self.room_state()
        if not isinstance(i,str) or not re.fullmatch("[a-f0-9]{32}",i):raise ValueError("Invalid room")
        if op=="room_read":return self.room_state(i,d.get("before"))
        if op=="room_create":
            agents=d.get("agents");title=d.get("title","")
            if not isinstance(agents,list) or not 1<=len(agents)<=len(AGENTS) or any(not isinstance(a,str) or a not in AGENTS for a in agents) or len(set(agents))!=len(agents):raise ValueError("参加AIを選択してください")
            if not isinstance(title,str) or len(title)>100:raise ValueError("Invalid title")
            existing=self.members(i)
            if existing:
                if set(existing)!=set(agents):raise ValueError("Room ID reused")
                return self.room_state(i)
            now=time.time()
            with self.db:
                self.db.execute("INSERT INTO rooms VALUES(?,?,?,?)",(i,title.strip() or "新しいチャット",now,now))
                self.db.executemany("INSERT INTO room_members VALUES(?,?,NULL)",[(i,a) for a in AGENTS if a in agents])
            # Save even if a browser is disconnected; UI can explicitly reconnect.
            try:return self.room_open(i)
            except ValueError as e:
                r=self.room_state(i);r["notice"]=str(e);return r
        if op=="room_open":return self.room_open(i)
        if op=="room_stop":
            j=d.get("id")
            if not isinstance(j,str) or not self.db.execute("SELECT 1 FROM room_jobs WHERE id=? AND room=?",(j,i)).fetchone():raise ValueError("Wrong room job")
            self.command(dict(op="stop",id=j))
            return self.room_state(i)
        if op=="round_stop":
            if not self.members(i):raise ValueError("Room not found")
            self.auto_limits.pop(i,None)
            self.db.execute("UPDATE room_rounds SET stopped=1 WHERE room=?",(i,));self.db.commit()
            return self.room_state(i)
        turn=None
        if op=="round_next":
            # Older Android clients may still call this; it is no longer an approval.
            if not automatic:return self.room_state(i)
            token=d.get("id")
            if not isinstance(token,str) or not re.fullmatch("[a-f0-9]{32}",token):raise ValueError("Invalid turn ID")
            if self.db.execute("SELECT 1 FROM round_turns t JOIN room_batches b ON b.id=t.batch WHERE t.batch=? AND b.room=?",(token,i)).fetchone():return self.room_state(i)
            turn=self.round_preview(i)
            if turn["status"]!="ready" or token!=turn["token"]:raise ValueError("輪番の準備が変わりました。最新の状態を確認してください")
            d=dict(id=token,text=turn["text"],targets=[turn["agent"]])
        elif op!="room_submit":raise ValueError("Invalid room operation")
        batch=d.get("id");p=d.get("text");targets=d.get("targets");m=self.members(i)
        if not isinstance(batch,str) or not re.fullmatch("[a-f0-9]{32}",batch) or not isinstance(p,str) or not p.strip() or (not turn and len(p)>16000):raise ValueError("Invalid prompt")
        if not isinstance(targets,list) or not targets or any(not isinstance(a,str) or a not in m for a in targets) or len(targets)!=len(set(targets)):raise ValueError("Invalid target")
        targets=[a for a in AGENTS if a in targets]
        existing=self.db.execute("SELECT room,prompt,targets FROM room_batches WHERE id=?",(batch,)).fetchone()
        if existing:
            if (existing["room"],existing["prompt"],json.loads(existing["targets"]))!=(i,p,targets):raise ValueError("Batch ID reused")
            return self.room_state(i)
        actual=targets if turn else targets[:1]
        for a in actual:
            if not self.room_ready(i,a):raise ValueError(a+"：会話画面が未接続。スレッドを接続してください")
            if any(j["agent"]==a for j in self.active()):
                raise ValueError(a+"：現在の回答を取得中です")
        payload=p if turn else self.conversation_payload(i,actual[0],[],"round" if len(targets)>1 else "human",human=p)
        rounds=d.get("rounds",3)
        if not turn and (type(rounds)!=int or not 0<=rounds<=1000):raise ValueError("Invalid rounds")
        now=time.time()
        with self.db:
            self.db.execute("INSERT INTO room_batches VALUES(?,?,?,?,?)",(batch,i,p,json.dumps(targets,ensure_ascii=False),now))
            for a in actual:
                j=hashlib.sha256((batch+":"+a).encode()).hexdigest()[:32];t=self.tabs[a][0]
                self.db.execute("INSERT INTO jobs(id,agent,prompt,state,created,url,deadline,detail) VALUES(?,?,?,?,?,?,?,?)",(j,a,payload,"QUEUED",now,t["url"],now+300,"投稿受付済み"))
                self.db.execute("INSERT INTO extension_jobs VALUES(?,?)",(j,t["tab"]))
                self.db.execute("INSERT INTO room_jobs VALUES(?,?,?)",(j,batch,i))
            if turn:
                seed=self.db.execute("SELECT seed FROM room_rounds WHERE room=?",(i,)).fetchone()["seed"]
                self.db.execute("INSERT INTO round_turns VALUES(?,?,?)",(batch,seed,turn["turn"]))
                self.db.execute("UPDATE room_rounds SET last=?,turn=? WHERE room=?",(batch,turn["turn"],i))
            elif len(m)>1 and set(targets)==set(m):
                self.db.execute("INSERT OR REPLACE INTO room_rounds VALUES(?,?,?,?,0)",(i,batch,batch,0))
            else:self.db.execute("UPDATE room_rounds SET stopped=1 WHERE room=?",(i,))
            self.db.execute("UPDATE rooms SET updated=?,title=CASE WHEN title='新しいチャット' THEN ? ELSE title END WHERE id=?",(now," ".join(p.split())[:40],i))
        if not turn:
            if len(m)>1 and set(targets)==set(m):self.auto_limits[i]=rounds*len(m) if rounds else float("inf")
            else:self.auto_limits.pop(i,None)
        return self.room_state(i)
    def current_conversation(self,a):
        r=self.db.execute("SELECT c.* FROM conversation_current x JOIN conversation_catalog c ON x.conversation=c.id WHERE x.agent=?",(a,)).fetchone()
        return dict(r) if r else None
    def select_conversation(self,a,u,i):
        self.db.execute("INSERT INTO conversation_catalog VALUES(?,?,?,?)",(i,a,u,time.time()))
        self.db.execute("INSERT OR REPLACE INTO conversation_current VALUES(?,?)",(a,i))
    def navigation_tick(self,tabs):
        actions=[]
        for a,n in self.navigation.items():
            if n["state"] not in ("QUEUED","OPENING","LOADING"):continue
            if time.time()>n["deadline"]:
                n.update(state="FAILED",detail="会話画面の確定タイムアウト");continue
            if n["state"]=="QUEUED":
                matches=tabs[a]
                if n.get("room") and len(matches)==1 and matches[0]["url"]==n.get("target") and (n["tab"] is None or matches[0]["tab"]==n["tab"]):
                    n.update(state="COMPLETE",tab=matches[0]["tab"],detail="会話画面を確認済み")
                    continue
                actions.append(dict(id=n["id"],agent=a,tab=n["tab"],previous=n["previous"],url=n.get("target",NEW_URL[a])))
            if n["state"]=="LOADING":
                matches=tabs[a]
                if len(matches)==1 and matches[0]["tab"]==n["tab"] and (matches[0]["url"]==n.get("target") if n.get("target") else home(matches[0]["url"])):
                    if not n.get("room"):
                        with self.db:self.select_conversation(a,matches[0]["url"],n["id"])
                    n.update(state="COMPLETE",detail="会話画面を確認")
        return actions
    def row(self,i):
        r=self.db.execute("SELECT * FROM jobs WHERE id=?",(i,)).fetchone()
        return dict(r) if r else None
    def update(self,i,**kw):
        self.db.execute("UPDATE jobs SET "+",".join(k+"=?" for k in kw)+" WHERE id=?",(*kw.values(),i))
        self.db.commit()
    def active(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM jobs WHERE state IN ('QUEUED','DRAFTING','READY','SENDING','WAITING')")]
    def expire(self):
        for n in self.navigation.values():
            if n["state"] in ("QUEUED","OPENING","LOADING") and time.time()>n["deadline"]:n.update(state="FAILED",detail="会話画面の確定タイムアウト")
        for j in self.active():
            if j["deadline"] and time.time()>j["deadline"]:
                self.update(j["id"],state="UNCERTAIN",detail="timeout; no automatic resend")
                self.candidates.pop(j["id"],None)
                self.missing_since.pop(j["id"],None)
                self.observe_gap_since.pop(j["id"],None)
    def observation_gap(self,j,reason):
        # A post has already been issued. Only defer a read; never retry a mutation.
        i=j["id"]
        self.candidates.pop(i,None)
        since=self.observe_gap_since.setdefault(i,time.monotonic())
        if time.monotonic()-since<15:
            self.update(i,detail="投稿済み。回答画面の確定待ち / "+reason)
        else:
            self.update(i,state="UNCERTAIN",detail=reason+" persisted; no automatic resend")
            self.observe_gap_since.pop(i,None)
        return {"ok":True}
    def state(self):
        self.expire()
        online=self.epoch is not None and time.monotonic()-self.seen<15
        return {"ok":True,"mode":"extension-auto","online":online,"conversations":{a:{"registered":bool(c),"confirmed":bool(c and not home(c["url"])),"current_matches":bool(c and online and len(self.tabs[a])==1 and self.tabs[a][0]["url"]==c["url"])} for a in AGENTS for c in [self.current_conversation(a)]},"navigation":{a:{k:n[k] for k in ("state","detail")} for a,n in self.navigation.items()},"tabs":{a:len(t) if online else 0 for a,t in self.tabs.items()},"jobs":[dict(r) for r in self.db.execute("SELECT id,agent,prompt,state,reply,detail,created FROM jobs ORDER BY created DESC LIMIT 12")]}
    def scan(self,d):
        epoch=d.get("epoch");rows=d.get("tabs")
        if not isinstance(epoch,str) or not re.fullmatch("[a-f0-9-]{36}",epoch) or not isinstance(rows,list) or len(rows)>100:raise ValueError("Invalid scan")
        tabs={a:[] for a in AGENTS};ids=set()
        for t in rows:
            a=t.get("agent");u=t.get("url");tab=t.get("tab")
            if a not in AGENTS or not route(a,u) or type(tab)!=int or tab<0 or tab in ids:raise ValueError("Invalid tab")
            ids.add(tab);tabs[a].append(dict(tab=tab,url=u))
        if self.epoch!=epoch:
            self.active_room=None
            self.auto_limits.clear()
            for j in self.active():
                self.update(j["id"],state="UNCERTAIN",detail="extension connection changed; no automatic resend")
            self.db.execute("UPDATE jobs SET state='UNCERTAIN',detail='extension connection changed before approval' WHERE state='DRAFT'")
            self.db.commit()
            self.candidates.clear()
            self.missing_since.clear()
            self.observe_gap_since.clear()
            for n in self.navigation.values():
                if n["state"] in ("QUEUED","OPENING","LOADING"):n.update(state="FAILED",detail="接続変更。新規会話は再実行しない")
        self.epoch=epoch;self.tabs=tabs;self.seen=time.monotonic()
        self.expire()
        self.advance_round()
        result=[]
        for j in self.active():
            i=j["id"];t=self.db.execute("SELECT tab FROM extension_jobs WHERE id=?",(i,)).fetchone()
            candidates=tabs[j["agent"]]
            # Chrome may omit a tab while its navigation is pending.
            # Only a previously issued post can wait; no new mutation is authorized.
            if j["state"]=="WAITING" and t and not candidates:
                self.candidates.pop(i,None)
                since=self.missing_since.setdefault(i,time.monotonic())
                if time.monotonic()-since<15:
                    self.update(i,detail="投稿操作済み。タブ遷移の確定待ち")
                    continue
            self.missing_since.pop(i,None)
            if len(candidates)!=1 or not t or candidates[0]["tab"]!=t["tab"]:
                self.update(i,state="UNCERTAIN",detail="target tab missing, changed or ambiguous")
                self.candidates.pop(i,None)
                continue
            current=candidates[0]["url"]
            if current!=j["url"] and not (j["state"] in ("SENDING","WAITING") and home(j["url"]) and not home(current) and not j["marker"] and not j["post"]):
                self.update(i,state="UNCERTAIN",detail="thread changed");continue
            result.append(dict(id=i,agent=j["agent"],prompt=j["prompt"],state=j["state"],url=j["url"],current=current,marker=j["marker"],tab=t["tab"]))
        return {"ok":True,"jobs":result,"navigation":self.navigation_tick(tabs)}
    def command(self,d,ext=False):
        self.expire()
        op=d.get("op")
        if not ext and op=="state":return self.state()
        if not ext and op in ("room_list","room_read","room_create","room_open","room_submit","room_stop","round_next","round_stop"):return self.room_command(d)
        if ext and op=="ext_scan":return self.scan(d)
        if ext and (d.get("epoch")!=self.epoch or self.epoch is None or time.monotonic()-self.seen>=15):raise ValueError("Extension offline")
        if not ext and op not in ("submit","draft","approve","stop","new_chat"):raise ValueError("Invalid operation")
        i=d.get("id")
        if not isinstance(i,str) or not re.fullmatch("[a-f0-9]{32}",i):raise ValueError("Invalid ID")
        if not ext and op=="new_chat":
            a=d.get("agent")
            if a not in AGENTS:raise ValueError("Invalid agent")
            if self.active_room and a in self.members(self.active_room):raise ValueError("Use room management")
            if self.epoch is None or time.monotonic()-self.seen>=15:raise ValueError("Extension offline")
            n=self.navigation.get(a)
            if n and n.get("id")==i:return self.state()
            if self.db.execute("SELECT 1 FROM conversation_catalog WHERE id=?",(i,)).fetchone():return self.state()
            if n and n["state"] in ("QUEUED","OPENING","LOADING"):raise ValueError("New chat already pending")
            if any(j["agent"]==a for j in self.active()):raise ValueError("Stop active tracking first")
            if len(self.tabs[a])>1:raise ValueError("Multiple tabs; select one first")
            t=self.tabs[a][0] if self.tabs[a] else None
            self.navigation[a]=dict(id=i,state="QUEUED",tab=t["tab"] if t else None,previous=t["url"] if t else None,deadline=time.time()+45,detail="新規会話を開く処理待ち")
            return self.state()
        if ext and op in ("ext_open_claim","ext_open_done"):
            a=d.get("agent");n=self.navigation.get(a)
            if not n or n.get("id")!=i or time.time()>n.get("deadline",0):raise ValueError("Navigation expired")
            if op=="ext_open_claim":
                if n["state"]!="QUEUED":raise ValueError("Already claimed")
                n.update(state="OPENING",detail="新規会話を開いています")
                return {"ok":True,"url":n.get("target",NEW_URL[a]),"tab":n["tab"],"previous":n["previous"]}
            if n["state"]!="OPENING":raise ValueError("Wrong navigation state")
            tab=d.get("tab")
            if d.get("success") is True and type(tab)==int and tab>=0 and (n["tab"] is None or n["tab"]==tab):
                n.update(state="LOADING",tab=tab,detail="新規会話画面の確認待ち")
                if not n.get("room"):
                    self.db.execute("UPDATE jobs SET state='STOPPED',detail='新規会話の開始により旧追跡を終了' WHERE agent=? AND state IN ('DRAFT','UNCERTAIN')",(a,))
                    self.db.commit()
            else:
                reason=d.get("reason");safe={"existing_tab","target_changed","navigation_failed","invalid_target"}
                n.update(state="FAILED",detail="会話を開けません / "+(reason if isinstance(reason,str) and reason in safe else "navigation_failed"))
            return {"ok":True}
        j=self.row(i)
        if not ext and op in ("submit","draft"):
            a=d.get("agent");p=d.get("text")
            if a not in AGENTS or not isinstance(p,str) or not p.strip() or len(p)>16000:raise ValueError("Invalid prompt")
            if j:
                if (j["agent"],j["prompt"])!=(a,p):raise ValueError("ID reused")
                return self.state()
            if self.active_room and a in self.members(self.active_room):raise ValueError("Use the selected room to post")
            n=self.navigation.get(a)
            if n and n["state"] in ("QUEUED","OPENING","LOADING"):raise ValueError("New chat is loading")
            if self.db.execute("SELECT 1 FROM jobs WHERE agent=? AND state IN ('DRAFT','QUEUED','DRAFTING','READY','WAITING','SENDING','UNCERTAIN')",(a,)).fetchone():raise ValueError("Resolve existing job first")
            if self.epoch is None or time.monotonic()-self.seen>=15 or len(self.tabs[a])!=1:raise ValueError("Open exactly one supported conversation tab for this AI")
            t=self.tabs[a][0]
            if self.db.execute("SELECT 1 FROM room_members WHERE agent=? AND url=?",(a,t["url"])).fetchone():raise ValueError("Use the saved room to post")
            with self.db:
                now=time.time()
                direct=op=="submit"
                self.db.execute("INSERT INTO jobs(id,agent,prompt,state,created,url,deadline,detail) VALUES(?,?,?,?,?,?,?,?)",(i,a,p,"QUEUED" if direct else "DRAFT",now,t["url"],now+300 if direct else None,"投稿受付済み。処理待ち" if direct else "投稿許可待ち"))
                self.db.execute("INSERT INTO extension_jobs VALUES(?,?)",(i,t["tab"]))
                c=self.current_conversation(a)
                if not c or c["url"]!=t["url"]:
                    # Existing tabs may be adopted only by an explicit human submission.
                    self.select_conversation(a,t["url"],i)
                    c=self.current_conversation(a)
                self.db.execute("INSERT INTO conversation_jobs VALUES(?,?)",(i,c["id"]))
            return self.state()
        if not j:raise ValueError("Job not found")
        if not ext:
            if op=="approve" and j["state"]=="DRAFT":
                t=self.db.execute("SELECT tab FROM extension_jobs WHERE id=?",(i,)).fetchone()
                if self.epoch is None or time.monotonic()-self.seen>=15 or not t or self.tabs[j["agent"]]!=[dict(tab=t["tab"],url=j["url"])]:
                    self.update(i,state="UNCERTAIN",detail="target changed before approval")
                else:self.update(i,state="QUEUED",deadline=time.time()+300,detail="投稿許可済み。処理待ち")
            if op=="stop" and j["state"] in ("DRAFT","QUEUED","DRAFTING","READY","WAITING","SENDING","UNCERTAIN"):
                self.update(i,state="STOPPED",detail="追跡停止。発行済み操作は取り消さない")
                self.candidates.pop(i,None)
                self.missing_since.pop(i,None)
                self.observe_gap_since.pop(i,None)
            return self.state()
        a=d.get("agent");u=d.get("url");tab=d.get("tab")
        t=self.db.execute("SELECT tab FROM extension_jobs WHERE id=?",(i,)).fetchone()
        if a!=j["agent"] or not route(a,u) or not t or type(tab)!=int or t["tab"]!=tab or self.tabs[a]!=[dict(tab=tab,url=u)]:raise ValueError("Wrong tab")
        if op=="ext_fail":
            reason=d.get("reason")
            if not isinstance(reason,str) or reason not in ("tab_not_active","no_page_result","Target changed","Ambiguous target","Page operation timed out","browser_operation_failed"):reason="observation interrupted"
            if j["state"]=="WAITING":
                return self.observation_gap(j,reason)
            if j["state"] in ("QUEUED","DRAFTING","READY","SENDING"):
                self.update(i,state="UNCERTAIN",detail="ブラウザ処理未確認 / "+reason+" / 再送なし")
                self.candidates.pop(i,None)
            return {"ok":True}
        if op=="ext_claim":
            if j["state"]!="QUEUED" or u!=j["url"]:raise ValueError("Not queued")
            self.update(i,state="DRAFTING",detail="入力中")
            return {"ok":True,"prompt":j["prompt"],"expiresAt":int(min(j["deadline"],time.time()+5)*1000)}
        if op=="ext_begin_send":
            if j["state"]!="READY" or u!=j["url"]:raise ValueError("Not ready")
            # Persist intent before the only permitted click.
            self.update(i,state="SENDING",detail="投稿処理中。自動再送なし")
            return {"ok":True,"prompt":j["prompt"],"marker":j["marker"],"expiresAt":int(min(j["deadline"],time.time()+5)*1000)}
        r=d.get("result")
        if not isinstance(r,dict):raise ValueError("Invalid result")
        if op=="ext_draft":
            if j["state"]!="DRAFTING":raise ValueError("Wrong state")
            status=r.get("status");reason=status if isinstance(status,str) and re.fullmatch("[a-z_]{1,64}",status) else "unknown"
            marker=r.get("marker")
            rm=self.db.execute("SELECT m.url FROM room_jobs q JOIN room_members m ON m.room=q.room AND m.agent=? WHERE q.id=?",(a,i)).fetchone()
            if rm and rm["url"] is None and r.get("status")=="filled" and marker!="":
                self.update(i,state="UNCERTAIN",detail="新規会話が空ではありません。再送なし");return {"ok":True}
            if r.get("status")=="filled" and r.get("url")==j["url"]==u and isinstance(marker,str) and len(marker)<=512:
                self.update(i,state="READY",marker=marker,detail="入力確認済み")
            else:self.update(i,state="UNCERTAIN",detail="下書き確認失敗 / "+reason+" / 再送なし")
            return {"ok":True}
        if op=="ext_sent":
            if j["state"]!="SENDING":raise ValueError("Wrong state")
            if r.get("status")=="sent_click":self.update(i,state="WAITING",detail="投稿操作済み。回答確認中")
            else:
                status=r.get("status");reason=status if isinstance(status,str) and re.fullmatch("[a-z_]{1,64}",status) else "unknown"
                self.update(i,state="UNCERTAIN",detail="投稿確認失敗 / "+reason+" / 再送なし")
            return {"ok":True}
        if op=="ext_observe":
            if j["state"]!="WAITING" or j["marker"] is None:raise ValueError("Not waiting")
            status=r.get("status")
            if status in ("route_not_supported","page_hidden") or (status=="thread_changed" and home(j["url"]) and not j["marker"] and not j["post"]):
                return self.observation_gap(j,status)
            if status in ("origin","artifact_not_supported","response_ambiguous","thread_changed","access_check","delivery_unconfirmed"):
                self.update(i,state="UNCERTAIN",detail=status)
                self.observe_gap_since.pop(i,None)
                self.candidates.pop(i,None)
                return {"ok":True}
            if status=="ok" and r.get("url")==u:
                self.observe_gap_since.pop(i,None)
            if r.get("status")!="ok" or r.get("url")!=u:
                self.candidates.pop(i,None)
                reason=status if isinstance(status,str) and re.fullmatch("[a-z_]{1,64}",status) else "unknown"
                self.update(i,detail="回答確認待ち / "+reason)
                return {"ok":True}
            marker=r.get("marker");reply=r.get("reply");rid=r.get("replyId")
            if not isinstance(marker,str) or not marker or marker==j["marker"]:
                self.candidates.pop(i,None)
                self.update(i,detail="投稿の新しい識別子を確認中")
                return {"ok":True}
            replacement=False
            if j["post"] and j["post"]!=marker and a=="モガドール" and j["url"]==u:
                ev=r.get("museEvidence")
                if isinstance(ev,dict):
                    ids=ev.get("ids")
                    if isinstance(ids,list) and 0<len(ids)<=256 and all(isinstance(v,str) and v for v in ids):
                        anchor=(len(ids)==1 if not j["marker"] else ids.count(j["marker"])==1 and ev.get("prior")==j["marker"])
                        replacement=bool(anchor and ev.get("adjacent") is True and ev.get("unique") is True and ids[-1]==marker and ids.count(marker)==1 and j["post"] not in ids and r.get("matched") is True and r.get("complete") is True and r.get("busy") is False)
            if a=="モガドール" and j["post"] and j["post"]!=marker and j["url"]==u and len(marker)<=512 and r.get("matched") is True and (r.get("busy") is True or r.get("complete") is not True):
                self.candidates.pop(i,None)
                self.update(i,detail="Muse 投稿IDの確定待ち（回答生成中）")
                return {"ok":True}
            if len(marker)>512 or r.get("matched") is not True or (j["post"] and j["post"]!=marker and not replacement):
                self.update(i,state="UNCERTAIN",detail="投稿識別子または本文の照合不一致 / unexpected post");return {"ok":True}
            if j["url"]!=u and not (home(j["url"]) and not home(u) and not j["marker"] and not j["post"]):
                self.update(i,state="UNCERTAIN",detail="thread changed");return {"ok":True}
            if home(j["url"]) and home(u) and not j["marker"]:
                # Do not bind an optimistic post ID on the new-chat route.
                self.candidates.pop(i,None)
                self.update(i,detail="初回投稿確認中。固有URL確定待ち")
                return {"ok":True}
            if not replacement:
                self.update(i,url=u,post=marker,detail="投稿確認済み。回答待ち")
                if not home(u):
                    self.db.execute("UPDATE room_members SET url=? WHERE agent=? AND room=(SELECT room FROM room_jobs WHERE id=?) AND url IS NULL",(u,a,i))
                    self.db.commit()
            if r.get("complete") is not True or r.get("busy") is not False or not isinstance(rid,str) or not rid or len(rid)>512 or rid==marker or not isinstance(reply,str) or not reply:
                self.candidates.pop(i,None);return {"ok":True}
            if len(reply)>64000:
                self.update(i,state="UNCERTAIN",detail="reply exceeds limit");return {"ok":True}
            candidate=(u,marker,rid,reply)
            old=self.candidates.get(i)
            if not old or old[0]!=candidate:
                self.candidates[i]=(candidate,time.monotonic());return {"ok":True}
            if time.monotonic()-old[1]<1:return {"ok":True}
            self.update(i,state="COMPLETE",post=marker,reply_id=rid,reply=reply,detail="投稿・回答照合完了")
            self.db.execute("UPDATE conversation_catalog SET url=? WHERE id=(SELECT conversation FROM conversation_jobs WHERE id=?)",(u,i))
            self.db.commit()
            self.candidates.pop(i,None);return {"ok":True}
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
    while True:
        header=f.read(4)
        if len(header)!=4:return
        n=struct.unpack("=I",header)[0]
        if not 0<n<=MAX:raise SystemExit("Invalid frame")
        raw=f.read(n)
        if len(raw)!=n:raise SystemExit("Incomplete frame")
        try:
            d=json.loads(raw)
            if not isinstance(d,dict) or d.get("op") not in ("ext_scan","ext_claim","ext_draft","ext_begin_send","ext_sent","ext_observe","ext_fail","ext_open_claim","ext_open_done"):raise ValueError("Invalid operation")
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
                sock.settimeout(8);sock.connect(SOCK)
                sock.sendall(json.dumps(d,ensure_ascii=False).encode()+b"\n")
                with sock.makefile("rb") as sf:r=json.loads(sf.readline(MAX+1))
        except Exception:r={"ok":False,"error":"Local bridge unavailable"}
        data=json.dumps(r,ensure_ascii=False).encode()
        sys.stdout.buffer.write(struct.pack("=I",len(data))+data);sys.stdout.buffer.flush()
def test():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        b=Bridge(Path(tmp)/"test.db");i="a"*32;a="ChatGPT";u="https://chatgpt.com/"
        epoch="a"*8+"-"+"b"*4+"-"+"c"*4+"-"+"d"*4+"-"+"e"*12
        def scan():return b.command(dict(op="ext_scan",epoch=epoch,tabs=[dict(agent=a,url=u,tab=1)]),True)
        def ext(op,**kw):return b.command(dict(op=op,id=i,agent=a,url=u,tab=1,epoch=epoch,**kw),True)
        def reject(fn):
            try:fn()
            except ValueError:return
            raise AssertionError("invalid transition accepted")
        scan()
        b.command(dict(op="draft",id=i,agent=a,text="hello"))
        reject(lambda:ext("ext_claim"))
        b.command(dict(op="approve",id=i))
        assert scan()["jobs"][0]["state"]=="QUEUED"
        ext("ext_claim")
        reject(lambda:ext("ext_claim"))
        ext("ext_draft",result=dict(status="filled",url=u,marker=""))
        ext("ext_begin_send")
        reject(lambda:ext("ext_begin_send"))
        ext("ext_sent",result=dict(status="sent_click"))
        # Pending navigation may temporarily hide the selected tab.
        def empty_scan():
            return b.command(dict(op="ext_scan",epoch=epoch,tabs=[]),True)
        assert empty_scan()["jobs"]==[]
        assert b.row(i)["state"]=="WAITING"
        reject(lambda:ext("ext_begin_send"))
        # A visible optimistic post at the home route must not bind the final identity.
        scan()
        ext("ext_observe",result=dict(status="ok",url=u,marker="optimistic",matched=True,complete=False,busy=True))
        assert b.row(i)["post"] is None
        u="https://chatgpt.com/c/abc";scan()
        assert i not in b.missing_since
        ext("ext_observe",result=dict(status="route_not_supported"))
        assert b.row(i)["state"]=="WAITING"
        scan()
        ext("ext_fail")
        assert b.row(i)["state"]=="WAITING"
        reject(lambda:ext("ext_begin_send"))
        r=dict(status="ok",url=u,marker="post",replyId="reply",reply="answer",matched=True,complete=True,busy=False)
        ext("ext_observe",result=dict(r,marker="",reply="stale"))
        assert b.row(i)["post"] is None and b.row(i)["reply"] is None
        assert i not in b.observe_gap_since
        ext("ext_observe",result=r)
        assert b.row(i)["state"]=="WAITING"
        b.candidates[i]=(b.candidates[i][0],time.monotonic()-2)
        ext("ext_observe",result=r)
        assert b.row(i)["state"]=="COMPLETE"
        assert b.current_conversation(a)["url"]==u
        i="b"*32
        b.command(dict(op="draft",id=i,agent=a,text="hello"))
        b.command(dict(op="approve",id=i))
        ext("ext_claim");ext("ext_draft",result=dict(status="filled",url=u,marker="post"))
        ext("ext_begin_send")
        epoch="ffffffff-ffff-ffff-ffff-ffffffffffff";scan()
        assert b.row(i)["state"]=="UNCERTAIN"
        reject(lambda:ext("ext_begin_send"))
        i="c"*32
        b.command(dict(op="stop",id="b"*32))
        b.command(dict(op="draft",id=i,agent=a,text="stop test"))
        b.command(dict(op="approve",id=i))
        b.command(dict(op="stop",id=i))
        reject(lambda:ext("ext_claim"))
        i="d"*32
        b.command(dict(op="draft",id=i,agent=a,text="timeout test"))
        b.command(dict(op="approve",id=i))
        b.update(i,deadline=time.time()-1)
        scan()
        assert b.row(i)["state"]=="UNCERTAIN"
        reject(lambda:ext("ext_claim"))
        b.command(dict(op="stop",id=i))
        i="e"*32
        b.command(dict(op="draft",id=i,agent=a,text="missing test"))
        b.command(dict(op="approve",id=i))
        ext("ext_claim");ext("ext_draft",result=dict(status="filled",url=u,marker="post"))
        ext("ext_begin_send");ext("ext_sent",result=dict(status="sent_click"))
        empty_scan()
        b.missing_since[i]=time.monotonic()-16
        empty_scan()
        assert b.row(i)["state"]=="UNCERTAIN"
        reject(lambda:ext("ext_begin_send"))
        scan()
        b.command(dict(op="stop",id=i))
        i="f"*32
        b.command(dict(op="draft",id=i,agent=a,text="wrong tab test"))
        b.command(dict(op="approve",id=i))
        ext("ext_claim");ext("ext_draft",result=dict(status="filled",url=u,marker="post"))
        ext("ext_begin_send");ext("ext_sent",result=dict(status="sent_click"))
        b.command(dict(op="ext_scan",epoch=epoch,tabs=[dict(agent=a,url=u,tab=2)]),True)
        assert b.row(i)["state"]=="UNCERTAIN"
        # One explicit submit atomically creates and queues the job.
        b.command(dict(op="stop",id=i))
        scan()
        i="1"*32
        request=dict(op="submit",id=i,agent=a,text="direct submit")
        b.command(request)
        assert b.row(i)["state"]=="QUEUED" and b.row(i)["deadline"]>time.time()
        b.command(request)
        assert len(scan()["jobs"])==1
        reject(lambda:b.command(dict(request,text="different")))
        reject(lambda:b.command(dict(request,id="2"*32)))
        ext("ext_claim")
        b.command(request)
        assert b.row(i)["state"]=="DRAFTING"
        reject(lambda:ext("ext_claim"))
        ext("ext_draft",result=dict(status="filled",url=u,marker="post"))
        ext("ext_begin_send")
        ext("ext_sent",result=dict(status="sent_click"))
        b.command(request)
        assert b.row(i)["state"]=="WAITING"
        r=dict(status="ok",url=u,marker="newpost",replyId="newreply",reply="answer",matched=True,complete=True,busy=False)
        ext("ext_observe",result=r)
        b.candidates[i]=(b.candidates[i][0],time.monotonic()-2)
        ext("ext_observe",result=r)
        assert b.row(i)["state"]=="COMPLETE"
        b.command(request)
        assert b.row(i)["state"]=="COMPLETE"
        i="3"*32
        b.command(dict(op="submit",id=i,agent=a,text="route timeout"))
        ext("ext_claim");ext("ext_draft",result=dict(status="filled",url=u,marker="newpost"))
        ext("ext_begin_send");ext("ext_sent",result=dict(status="sent_click"))
        ext("ext_observe",result=dict(status="route_not_supported"))
        b.observe_gap_since[i]=time.monotonic()-16
        scan()
        ext("ext_observe",result=dict(status="route_not_supported"))
        assert b.row(i)["state"]=="UNCERTAIN"
        reject(lambda:ext("ext_begin_send"))
        b.command(dict(op="stop",id=i))
        i="4"*32
        b.command(dict(op="submit",id=i,agent=a,text="access check"))
        ext("ext_claim");ext("ext_draft",result=dict(status="filled",url=u,marker="newpost"))
        ext("ext_begin_send");ext("ext_sent",result=dict(status="sent_click"))
        ext("ext_observe",result=dict(status="access_check"))
        assert b.row(i)["state"]=="UNCERTAIN"
        b.command(dict(op="stop",id=i))
        i="5"*32
        b.command(dict(op="new_chat",id=i,agent=a))
        assert scan()["navigation"][0]["url"]==NEW_URL[a]
        nav=b.command(dict(op="ext_open_claim",id=i,agent=a,epoch=epoch),True)
        assert nav["tab"]==1 and nav["previous"]==u
        reject(lambda:b.command(dict(op="ext_open_claim",id=i,agent=a,epoch=epoch),True))
        b.command(dict(op="ext_open_done",id=i,agent=a,epoch=epoch,success=True,tab=1),True)
        u=NEW_URL[a];scan()
        assert b.navigation[a]["state"]=="COMPLETE"
        assert b.current_conversation(a)["url"]==u
        a="モガドール";u=NEW_URL[a];scan()
        i="6"*32
        b.command(dict(op="submit",id=i,agent=a,text="muse first"))
        ext("ext_claim");ext("ext_draft",result=dict(status="filled",url=u,marker=""))
        ext("ext_begin_send");ext("ext_sent",result=dict(status="sent_click"))
        ext("ext_observe",result=dict(status="ok",url=u,marker="home-post",matched=True,complete=False,busy=True))
        assert b.row(i)["post"] is None
        u="https://muse.ai/thread/12345678-1234-1234-1234-123456789abc";scan()
        ext("ext_observe",result=dict(status="ok",url=u,marker="temporary",matched=True,complete=False,busy=True))
        assert b.row(i)["post"]=="temporary"
        ext("ext_observe",result=dict(status="ok",url=u,marker="real",matched=True,complete=False,busy=True))
        assert b.row(i)["post"]=="temporary" and b.row(i)["state"]=="WAITING"
        result=dict(status="ok",url=u,marker="real",replyId="reply",reply="answer",matched=True,complete=True,busy=False,museEvidence=dict(ids=["real"],prior="",adjacent=True,unique=True))
        ext("ext_observe",result=result)
        b.candidates[i]=(b.candidates[i][0],time.monotonic()-2)
        ext("ext_observe",result=result)
        assert b.row(i)["state"]=="COMPLETE" and b.row(i)["post"]=="real" and b.current_conversation(a)["url"]==u
        i="7"*32
        b.command(dict(op="submit",id=i,agent=a,text="muse wrong receipt"))
        ext("ext_claim");ext("ext_draft",result=dict(status="filled",url=u,marker="real"))
        ext("ext_begin_send");ext("ext_sent",result=dict(status="sent_click"))
        ext("ext_observe",result=dict(status="ok",url=u,marker="temp2",matched=True,complete=False,busy=True))
        ext("ext_observe",result=dict(result,marker="unexpected",museEvidence=dict(ids=["other","unexpected"],prior="other",adjacent=True,unique=True)))
        assert b.row(i)["state"]=="UNCERTAIN"
        assert not route(a,"https://accounts.google.com/")
        assert not route(a,"https://chatgpt.com.evil/")
        b.db.close()
    room_test()
    print("Extension automated relay offline regression PASS")


def legacy_flow_test():
    order=list(AGENTS)
    def event(a,text,k):return dict(agent=a,reply=text,id=k)
    c,m,d=order
    assert conversation_plan(order,[event(c,"hello","1")])["agent"]==m
    assert conversation_plan(order,[event(c,"hello\n@STOP","1")])["status"]=="stopped"
    assert conversation_plan(order,[event(c,"hello\n@YOU","1")])["detail"]=="@YOU"
    first=event(c,"question\n@モガドール @Claude","1")
    second=event(m,"answer\n@Claude","2")
    third=event(d,"answer","3")
    p=conversation_plan(order,[first,second]);assert p["agent"]==d and p["keys"]==["1"]
    p=conversation_plan(order,[first,second,third]);assert p["agent"]==c and p["kind"]=="return" and p["keys"]==["2","3"]
    p=conversation_plan(order,[first,second,third,event(c,"summary","4")]);assert p["agent"]==m and p["kind"]=="round"
    p=conversation_plan(order,[event(c,"question\n@YOU @モガドール","1"),second]);assert p["detail"]=="@YOU"
    assert mentions("example @STOP",order,c)==([],None)
    assert mentions("~~~\n@STOP",order,c)==([],None)
    print("Legacy conversation flow regression PASS")

def room_test():
    import tempfile
    legacy_flow_test()
    with tempfile.TemporaryDirectory() as tmp:
        db=Path(tmp)/"rooms.db";b=Bridge(db)
        epoch="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        urls={"ChatGPT":"https://chatgpt.com/c/old","モガドール":"https://muse.ai/thread/old"}
        tabs={"ChatGPT":1,"モガドール":2}
        def scan():
            return b.command(dict(op="ext_scan",epoch=epoch,tabs=[dict(agent=a,url=u,tab=tabs[a]) for a,u in urls.items()]),True)
        def reject(fn):
            try:fn()
            except ValueError:return
            raise AssertionError("invalid room operation accepted")
        def nav():
            for n in scan()["navigation"]:
                a=n["agent"];q=dict(epoch=epoch,id=n["id"],agent=a)
                grant=b.command(dict(op="ext_open_claim",**q),True)
                assert grant["url"]==n["url"]
                urls[a]=grant["url"]
                b.command(dict(op="ext_open_done",success=True,tab=tabs[a],**q),True)
            scan()
        def finish(a,text,marker,previous=""):
            j=next(j for j in b.active() if j["agent"]==a);i=j["id"]
            def ext(op,**kw):
                return b.command(dict(op=op,epoch=epoch,id=i,agent=a,url=urls[a],tab=tabs[a],**kw),True)
            grant=ext("ext_claim")
            ext("ext_draft",result=dict(status="filled",url=urls[a],marker=previous))
            assert ext("ext_begin_send")["prompt"]==grant["prompt"]
            ext("ext_sent",result=dict(status="sent_click"))
            if home(urls[a]):
                urls[a]="https://chatgpt.com/c/first" if a=="ChatGPT" else "https://muse.ai/thread/first"
                scan()
            result=dict(status="ok",url=urls[a],marker=marker,matched=True,replyId="reply-"+marker,reply=text,complete=True,busy=False)
            ext("ext_observe",result=result)
            b.candidates[i]=(b.candidates[i][0],time.monotonic()-2)
            ext("ext_observe",result=result)
            assert b.row(i)["state"]=="COMPLETE"
            return i,grant["prompt"]
        scan();one="a"*32;two="b"*32;batch="c"*32
        r=b.command(dict(op="room_create",room=one,agents=list(urls),title=""))
        assert len(r["room"]["members"])==2 and not any(m["ready"] for m in r["room"]["members"])
        nav()
        assert all(m["ready"] for m in b.room_state(one)["room"]["members"])
        req=dict(op="room_submit",room=one,id=batch,text="hello",targets=list(urls))
        b.command(req);b.command(req)
        assert len(b.active())==1 and b.active()[0]["agent"]=="ChatGPT"
        assert len(b.room_state(one)["history"])==1
        reject(lambda:b.command(dict(req,targets=["Claude"])))
        reject(lambda:b.command(dict(req,text="other")))
        i,prompt=finish("ChatGPT","answer","post-g")
        assert "[YOU]\nhello" in prompt
        preview=b.round_preview(one)
        assert preview["status"]=="ready" and preview["agent"]=="モガドール"
        assert "[YOU]\nhello" in preview["text"] and "[ChatGPT]\nanswer" in preview["text"]
        scan() # No next-turn button or approval request.
        scan() # Repeated scans must not enqueue the same turn twice.
        assert len(b.active())==1 and b.active()[0]["agent"]=="モガドール"
        assert b.round_preview(one)["status"]=="waiting"
        _,prompt=finish("モガドール","next answer","post-m")
        assert prompt==preview["text"]
        assert b.round_preview(one)["agent"]=="ChatGPT"
        assert "[モガドール]\nnext answer" in b.round_preview(one)["text"]
        assert b.round_preview(one)["text"].count("【発言指示】")==1
        saved=dict(urls)
        assert b.members(one)==saved and b.room_state(one)["room"]["title"]=="hello"
        # An old unfinished job must not prevent navigation or a new submission.
        scan()
        old=b.active()[0]["id"];b.update(old,state="UNCERTAIN")
        b.command(dict(op="room_create",room=two,agents=["ChatGPT"],title="Second"))
        nav()
        assert urls["ChatGPT"]==NEW_URL["ChatGPT"]
        assert b.room_state(two)["history"]==[]
        reject(lambda:b.command(dict(req,id="d"*32)))
        reject(lambda:b.command(dict(op="room_stop",room=two,id=i)))
        b.command(dict(op="room_submit",room=two,id="e"*32,text="fresh",targets=["ChatGPT"]))
        assert len(b.active())==1 and b.active()[0]["agent"]=="ChatGPT"
        fresh=b.active()[0]["id"]
        b.command(dict(op="room_open",room=one));nav()
        assert b.row(fresh)["state"]=="STOPPED"
        assert urls==saved and all(m["ready"] for m in b.room_state(one)["room"]["members"])
        assert len(b.room_state(one)["history"][0]["jobs"])==1
        assert b.round_preview(one)["status"]=="stopped"
        b.command(dict(op="round_stop",room=one))
        b.db.close();b=Bridge(db)
        assert b.members(one)==saved and len(b.room_state(one)["history"])==3
        assert b.round_preview(one)["status"]=="stopped"
        assert b.active_room is None
        b.db.close()
    print("Room isolation, history, multi-target and restore offline regression PASS")
    ready_route_test()
    print("Automatic round robin and stop regression PASS")

def ready_route_test():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        b=Bridge(Path(tmp)/"ready.db")
        epoch="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        tabs=[dict(agent=a,url=NEW_URL[a],tab=k) for k,a in enumerate(AGENTS,1)]
        def scan():return b.command(dict(op="ext_scan",epoch=epoch,tabs=tabs),True)
        scan()
        i="a"*32
        r=b.command(dict(op="room_create",room=i,agents=list(AGENTS)[:2],title="Test"))
        assert all(m["ready"] for m in r["room"]["members"])
        assert scan()["navigation"]==[]
        tabs[0]["tab"]=8;scan()
        assert not next(m for m in b.room_state(i)["room"]["members"] if m["agent"]=="ChatGPT")["ready"]
        b.command(dict(op="room_open",room=i))
        assert all(m["ready"] for m in b.room_state(i)["room"]["members"])
        b.db.close()
    print("Already-open chat route readiness regression PASS")
    print("Round payload delivery and history regression PASS")

if __name__=="__main__":
    if sys.argv[1:]==["--server"]:server()
    elif sys.argv[1:]==["--test"]:test()
    else:native()
