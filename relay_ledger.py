"""Provider-neutral durable delivery ledger, based on Android v0.36.0 DeliveryEngine.

No network access or browser automation. A permitted transport supplies its own
opaque post and reply receipts. A caller must explicitly reconcile an uncertain
delivery; restarting never makes a dispatched job eligible for retransmission.
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

STATES = ("queued", "dispatch", "wait", "posted", "complete", "cancelled", "uncertain")


class Ledger:
    def __init__(self, path):
        self.path = path
        with self.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS relay_deliveries(
                event_id TEXT NOT NULL, target TEXT NOT NULL, body TEXT NOT NULL,
                state TEXT NOT NULL, post_id TEXT, reply_id TEXT, reply TEXT,
                PRIMARY KEY(event_id,target))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS relay_active_target
                ON relay_deliveries(target) WHERE state IN
                ('dispatch','wait','posted','uncertain')""")

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def row(db, event, target):
        r = db.execute("SELECT * FROM relay_deliveries WHERE event_id=? AND target=?",
                       (event,target)).fetchone()
        if r is None:
            raise ValueError("unknown delivery")
        return r

    def enqueue(self, event, target, body):
        if not all(isinstance(x,str) and x.strip() for x in (event,target,body)):
            raise ValueError("empty delivery field")
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO relay_deliveries(event_id,target,body,state) VALUES(?,?,?,'queued')",
                       (event,target,body))
            r = self.row(db,event,target)
            if r["body"] != body:
                raise ValueError("delivery identity reused with different content")
            return dict(r)

    def claim(self, target):
        with self.tx() as db:
            if db.execute("SELECT 1 FROM relay_deliveries WHERE target=? AND state IN ('dispatch','wait','posted','uncertain')",
                          (target,)).fetchone():
                return None
            r = db.execute("SELECT * FROM relay_deliveries WHERE target=? AND state='queued' ORDER BY rowid LIMIT 1",
                           (target,)).fetchone()
            if r is None:
                return None
            db.execute("UPDATE relay_deliveries SET state='dispatch' WHERE event_id=? AND target=?",
                       (r["event_id"],target))
            return dict(self.row(db,r["event_id"],target))

    def waiting(self,event,target):
        with self.tx() as db:
            r=self.row(db,event,target)
            if r["state"] not in ("dispatch","wait"):
                raise ValueError("not dispatched")
            db.execute("UPDATE relay_deliveries SET state='wait' WHERE event_id=? AND target=?",(event,target))

    def posted(self,event,target,post_id):
        if not isinstance(post_id,str) or not post_id.strip():
            raise ValueError("missing receipt")
        with self.tx() as db:
            r=self.row(db,event,target)
            if r["state"] not in ("dispatch","wait","posted","uncertain","complete"):
                raise ValueError("not dispatched")
            if r["post_id"] is not None and r["post_id"]!=post_id:
                raise ValueError("post receipt changed")
            if r["state"]!="complete":
                db.execute("UPDATE relay_deliveries SET state='posted',post_id=? WHERE event_id=? AND target=?",
                           (post_id,event,target))

    def complete(self,event,target,post_id,reply_id,reply):
        if not all(isinstance(x,str) and x.strip() for x in (post_id,reply_id,reply)):
            raise ValueError("missing reply or receipt")
        with self.tx() as db:
            r=self.row(db,event,target)
            if r["state"] not in ("posted","complete") or r["post_id"]!=post_id:
                raise ValueError("reply without matching post receipt")
            if r["state"]=="complete":
                if (r["reply_id"],r["reply"])!=(reply_id,reply):
                    raise ValueError("conflicting reply")
                return
            db.execute("UPDATE relay_deliveries SET state='complete',reply_id=?,reply=? WHERE event_id=? AND target=?",
                       (reply_id,reply,event,target))

    def recover(self):
        """Call only after exclusive ownership and previous workers have stopped."""
        with self.tx() as db:
            return db.execute("UPDATE relay_deliveries SET state='uncertain' WHERE state IN ('dispatch','wait','posted')").rowcount

    def cancel(self,event,target):
        with self.tx() as db:
            r=self.row(db,event,target)
            if r["state"]=="cancelled":
                return
            if r["state"]!="queued":
                raise ValueError("cannot cancel potentially submitted delivery")
            db.execute("UPDATE relay_deliveries SET state='cancelled' WHERE event_id=? AND target=?",(event,target))

    def get(self,event,target):
        with self.tx() as db:
            return dict(self.row(db,event,target))


def self_test():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"relay.db"
        a=Ledger(path)
        a.enqueue("e1","ChatGPT","同一文")
        a.enqueue("e1","ChatGPT","同一文")
        a.enqueue("e2","ChatGPT","同一文")
        a.enqueue("e1","Claude","同一文")
        assert a.claim("ChatGPT")["event_id"]=="e1"
        assert a.claim("ChatGPT") is None
        assert a.claim("Claude")["event_id"]=="e1"
        a.waiting("e1","ChatGPT")
        a.posted("e1","ChatGPT","p1")
        try:
            a.complete("e1","ChatGPT","wrong","r1","reply")
        except ValueError:
            pass
        else:
            raise AssertionError("wrong receipt accepted")
        a=Ledger(path)
        assert a.recover()==2
        assert a.claim("ChatGPT") is None
        a.posted("e1","ChatGPT","p1")
        reply="回答\n"+"x"*35984
        a.complete("e1","ChatGPT","p1","r1",reply)
        a.complete("e1","ChatGPT","p1","r1",reply)
        assert a.get("e1","ChatGPT")["reply"]==reply
        assert a.claim("ChatGPT")["event_id"]=="e2"
        assert a.claim("Claude") is None
        a.enqueue("e3","Muse","test")
        a.cancel("e3","Muse")
        assert a.claim("Muse") is None
    print("relay ledger self-test PASS")


if __name__=="__main__":
    self_test()
