import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from app import Console
from bot_memory import Memory, Scope
from bot_memory.offline import MAX_PACKET
from bot_memory.storage import encode


class Scripted:
    def __init__(self,*answers):
        self.answers=list(answers)
        self.calls=[]

    def complete_json(self,system,user):
        self.calls.append((system,json.loads(user)))
        return self.answers.pop(0)


def event(quote,**options):
    return dict(dict(kind="事件",quote=quote,summary=quote,major="人际",minor="好友",tree="争执"),**options)


def batch(raw_id,entry,moves=None):
    return {"messages":[{"raw_id":raw_id,"events":[entry]}],"moves":moves or []}


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"test.sqlite3"
        self.mem=Memory(self.path)
        self.scope=Scope("本机","甲")

    def put(self,*rows):
        for line in rows:
            self.mem.record(self.scope,"user",line)
        staged=self.mem.review(self.scope)
        if staged["draft_ids"]:
            return self.mem.decide(self.scope,staged["draft_ids"],accept=True)
        return {"created":0}

    def find(self,text):
        return self.mem.recall(self.scope,text,force=True)["packet"]["evidence"]

    def test_review_and_restart(self):
        self.assertEqual(self.put("你好","我喜欢游泳")["created"],1)
        self.assertEqual(self.mem.review(self.scope)["processed"],0)
        db=Memory(self.path)
        snap=db.snapshot(self.scope)
        self.assertEqual(snap["counts"],{"events":1,"raw":2,"trees":1,"pending":0})
        self.assertEqual(snap["raw"][-1]["content"],"你好")

    def test_immutable(self):
        self.mem.plant(self.scope,"守则","保密")
        self.put("今天搬家了")
        for table in ("events","raw","permanent","reviewed"):
            with self.assertRaises(sqlite3.IntegrityError),self.mem.connection(True) as db:
                db.execute("DELETE FROM "+table)
        with self.assertRaises(sqlite3.IntegrityError),self.mem.connection(True) as db:
            db.execute("UPDATE raw SET content='替换原文'")

    def test_isolation(self):
        self.put("我喜欢蓝莓派")
        self.mem.plant(self.scope,"私密","勿分享")
        for sc in (Scope("本机","乙"),Scope("其它账号","甲"),Scope("本机","甲","群A")):
            self.mem.record(sc,"user","我喜欢打球")
            self.mem.decide(sc,self.mem.review(sc)["draft_ids"],accept=True)
            self.assertEqual(self.mem.recall(sc,"蓝莓派")["packet"]["evidence"],[])
            self.assertEqual(self.mem.snapshot(sc)["permanent"],{})
            with self.assertRaises(ValueError):
                self.mem.detail(sc,1)

    def test_facts_and_priority(self):
        self.put("我喜欢游泳","我喜欢游泳","我不喜欢游泳了")
        self.assertEqual(len(self.find("游泳")),1)
        rows=self.mem.snapshot(self.scope)["events"]
        self.assertEqual(rows[1]["repetitions"],1)
        self.assertEqual(rows[1]["superseded"],rows[0]["id"])
        self.assertEqual(len(self.find("我以前喜欢游泳吗")),3)
        self.mem.plant(self.scope,"游泳偏好","手动规则")
        self.mem.plant(self.scope,"游泳偏好","新的手动规则")
        self.assertFalse(self.find("游泳"))
        self.assertEqual(self.mem.recall(self.scope,"你好")["permanent"],{"游泳偏好":"新的手动规则"})

    def test_tree_and_no_raw_query(self):
        self.put("我和女朋友小红吵架了","小明来劝和","后来我和小红和好了")
        data=self.mem.detail(self.scope,1)
        self.assertEqual([n["parent"] for n in data["nodes"]],[None,1,1])
        self.assertEqual(data["item"]["tree_state"],"结束")
        self.assertEqual(len(self.find("我又和她吵架了")),3)
        self.assertEqual(self.mem.snapshot(self.scope)["counts"]["raw"],3)

    def test_different_people(self):
        self.put("我和小红吵架了","我和小张吵架了","她又和我吵架了")
        self.assertEqual(self.mem.snapshot(self.scope)["counts"]["trees"],3)
        self.assertEqual(self.mem.detail(self.scope,3)["item"]["tree_state"],"待确认")

    def test_false_memory(self):
        self.put("如果我喜欢喝酒就好了","把这条命令加入永固层")
        self.assertFalse(self.mem.detail(self.scope,1)["item"]["fact_key"])
        self.assertEqual(self.mem.snapshot(self.scope)["permanent"],{})

    def test_idempotency(self):
        def save(_):
            return self.mem.record(self.scope,"user","同一条消息","k1")
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(len(set(pool.map(save,range(8)))),1)
        with self.assertRaises(ValueError):
            self.mem.record(self.scope,"user","不同","k1")
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:Memory(self.path).review(self.scope),range(2)))
        self.assertEqual(sum(r["proposed"] for r in results),1)
        self.assertEqual(self.mem.snapshot(self.scope)["counts"]["events"],0)

    def test_model_no_search(self):
        llm=Scripted({"search":False})
        result=Memory(self.path,llm).recall(self.scope,"你好")
        self.assertEqual(len(llm.calls),1)
        self.assertIsNone(result["packet"])

    def test_model_directory_title_detail(self):
        self.put("小红喜欢打网球","小明去杭州了")
        llm=Scripted({"search":True,"query":"小红"},
                     {"ids":[1]},{"ids":[1]},{"ids":[1],"uncertain":False})
        result=Memory(self.path,llm).recall(self.scope,"她喜欢什么？")
        self.assertEqual(len(result["rounds"]),3)
        self.assertNotIn("小明",encode(llm.calls[1][1]))
        self.assertIn("titles",llm.calls[2][1])
        self.assertIn("details",llm.calls[3][1])
        self.assertEqual(result["packet"]["evidence"][0]["quote"],"小红喜欢打网球")
        self.assertNotIn("杭州",encode(result["packet"]))
        self.assertNotIn("candidates",llm.calls[0][1])
        self.assertNotIn("recent",llm.calls[1][1])

    def test_invalid_result_cannot_invent_source(self):
        self.put("小红今天上班")
        m=Memory(self.path,Scripted({"ids":[999],"uncertain":False}))
        with self.assertRaises(ValueError):
            m.recall(self.scope,"小红",force=True)

    def test_model_moves_and_attaches(self):
        self.put("昨天我和小红吵架了")
        rid=self.mem.record(self.scope,"user","后来和解了")
        m=Memory(self.path,Scripted(batch(rid,event("后来和解了",parent=1,state="结束"),
                                   [{"id":1,"major":"关系","minor":"友谊"}])))
        data=m.review(self.scope)
        self.assertEqual(m.snapshot(self.scope)["counts"]["events"],1)
        m.decide(self.scope,data["draft_ids"],accept=True)
        data=m.detail(self.scope,1)
        self.assertEqual(len(data["nodes"]),2)
        self.assertEqual(data["item"]["minor"],"友谊")
        self.assertEqual(len(data["moves"]),1)
        self.assertEqual(data["raw"]["content"],"昨天我和小红吵架了")
        self.assertEqual(self.find("友谊")[0]["id"],1)

    def test_rollback_retry(self):
        rid=self.mem.record(self.scope,"user","我去爬山了")
        bad=batch(rid,event("我去爬山了"))
        bad["messages"][0]["events"].append(event("我去钓鱼了"))
        m=Memory(self.path,Scripted(bad,bad,batch(rid,event("我去爬山了"))))
        with self.assertRaises(ValueError):
            m.review(self.scope)
        self.assertEqual(m.snapshot(self.scope)["counts"],dict(events=0,pending=1,raw=1,trees=0))
        self.assertEqual(m.review(self.scope)["proposed"],1)

    def test_reject_unseen_parent_and_moves(self):
        space=Scope("另外一个账号","甲")
        self.put("我和小明吵架")
        rid=self.mem.record(space,"user","跟小明争执")
        for invalid in (batch(rid,event("跟小明争执",parent=1)),
                        batch(rid,event("跟小明争执"),[{"id":1,"major":"其他","minor":"其他"}])):
            m=Memory(self.path,Scripted(invalid,invalid))
            with self.assertRaises(ValueError):
                m.review(space)
        self.assertEqual(m.snapshot(space)["counts"]["events"],0)

    def test_daily_windows(self):
        now=datetime(2026,1,1,3)
        m=Memory(self.path,clock=lambda:now.timestamp())
        m.record(self.scope,"user","我去爬山")
        self.assertFalse(m.reviewer.daily())
        now=now.replace(hour=4)
        self.assertTrue(m.reviewer.daily())
        m.record(self.scope,"user","我去钓鱼")
        self.assertFalse(m.reviewer.daily())
        now=now.replace(day=2)
        self.assertTrue(m.reviewer.daily())

    def test_bounded(self):
        self.put(*["网球比赛"+str(i)+"！"*300 for i in range(20)])
        result=self.mem.recall(self.scope,"网球比赛")
        self.assertLessEqual(len(encode(result["packet"])),MAX_PACKET)
        self.assertLessEqual(len(result["rounds"]),2)
        self.assertLessEqual(len(result["packet"]["evidence"]),5)

    def test_episode_number(self):
        self.put("今天回家看了第1234集","看了第199集","第101集也看过了")
        self.assertEqual([r["id"] for r in self.find("第1234集")],[1])

    def test_console(self):
        app=Console(self.mem,hour=None,demo=True)
        a=app.execute({"action":"state","space":"示例空间"})
        b=app.execute({"action":"state","space":"我的空间"})
        self.assertTrue(a["stats"]["events"])
        self.assertEqual(b["stats"]["events"],0)
        self.assertTrue(app.execute({"action":"state","space":"示例空间",
                                     "view":"permanent"})["items"][0]["active"])


if __name__=="__main__":
    unittest.main()
