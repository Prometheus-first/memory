"""完整对话周期、人工审核和目录检索的回归测试，隔离临时数据库，不请求网络。"""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app import Console
from bot_memory import Memory, Scope
from bot_memory.chat import Chat, WindowFull
from bot_memory.lifecycle import SECTIONS, archive, checkpoint, compress, current
from bot_memory.review import Reviewer
from test_memory import Scripted


class SummaryClient:
    model="测试模型"

    def __init__(self):
        self.answers=[]
        self.summaries=[]

    def stream_text(self,messages):
        self.answers.append(messages)
        yield "已回复"

    def complete_json(self,system,user):
        data=json.loads(user)
        self.summaries.append(data)
        previous=data["previous"]
        result={key:[] for key in SECTIONS}
        if isinstance(previous,dict):
            result.update(previous)
        result[SECTIONS[0]]=[*result[SECTIONS[0]],"至第"+str(data["turns"][-1]["id"])+"轮。"]
        return result


class CycleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"test.db"
        self.now=datetime(2026,1,1,12,0)
        self.clock=lambda:self.now.timestamp()
        self.client=SummaryClient()
        self.sc=Scope("console","我的空间")
        self.mem=Memory(self.path,self.client,clock=self.clock)
        self.chat=Chat(self.mem)

    def send(self,i):
        return self.chat.reply(self.sc,dict(nonce=str(i),text="问题"+str(i)),lambda *a:None)

    def fill(self,start,end):
        with self.mem.connection(True) as db:
            for i in range(start,end+1):
                ids=[]
                for role,content in (("user",f"问题{i}"),("assistant",f"回答{i}")):
                    ids.append(db.execute("INSERT INTO raw(space,role,content,ts) VALUES(?,?,?,?)",
                                   (self.sc.key,role,content,self.clock())).lastrowid)
                db.execute("INSERT INTO chat_turns(space,nonce,question,answer,refs) VALUES(?,?,?,?,'null')",
                           (self.sc.key,str(i),*ids))

    def records(self,day="2026-01-01"):
        path=self.mem.archives / self.sc.key / (day+".txt")
        return [json.loads(row) for row in path.read_text("utf-8").splitlines()]

    def test_2000_and_reload(self):
        self.mem.plant(self.sc,"称谓","小七")
        self.fill(1,999)
        self.send(1000)
        self.assertEqual(len(self.client.answers[0]),2000)
        self.assertEqual(self.client.answers[0][1]["content"],"问题1")
        self.assertEqual(len(self.records()),1000)
        self.assertEqual(self.chat.history(self.sc)["cycle"]["rounds"],0)
        self.mem=Memory(self.path,self.client,clock=self.clock)
        self.chat=Chat(self.mem)
        self.send(1001)
        self.assertEqual(len(self.client.answers[-1]),102)
        self.assertEqual([x["content"] for x in self.client.answers[-1][1:-1]],
                         [v for i in range(951,1001) for v in (f"问题{i}", f"回答{i}" if i<1000 else "已回复")])
        self.assertEqual(self.chat.history(self.sc)["cycle"]["rounds"],1)
        self.assertIn("小七",self.client.answers[-1][0]["content"])
        self.assertIn("至第950轮",self.client.answers[-1][0]["content"])
        self.assertEqual([r["id"] for block in self.client.summaries for r in block["turns"]],list(range(1,951)))
        self.fill(1002,1999)
        self.send(2000)
        self.send(2000)
        self.assertEqual([r["轮次"] for r in self.records()],list(range(1,2001)))
        self.assertEqual(self.chat.history(self.sc)["cycle"]["cycles"],2)
        self.mem.plant(self.sc,"称谓","小八")
        self.send(2001)
        system=self.client.answers[-1][0]["content"]
        for phrase in ("小八","至第950轮","至第1950轮",*SECTIONS):
            self.assertIn(phrase,system)
        self.assertNotIn("小七",system)
        self.assertEqual([v["content"] for v in self.client.answers[-1][1:-1:2]],
                         [f"问题{i}" for i in range(1951,2001)])
        self.assertEqual([r["id"] for block in self.client.summaries for r in block["turns"]],list(range(1,1951)))

    def test_short_day_and_midnight(self):
        chat=self.chat
        chat._write(self.sc,"abc","换行\n文字🤔","回答\n\n你好",None)
        self.now=datetime(2026,1,2,0,10)
        chat._write(self.sc,"def","问题2","回答2",None)
        self.assertEqual(archive(self.mem,self.sc.key),2)
        self.assertEqual(archive(self.mem,self.sc.key),0)
        self.assertEqual(self.records()[0]["用户"],"换行\n文字🤔")
        self.assertEqual(self.records("2026-01-02")[0]["轮次"],2)
        self.send(3)
        self.assertIn("换行\n文字🤔",self.client.answers[-1][1]["content"])
        self.assertEqual(chat.history(self.sc)["cycle"]["rounds"],3)
        self.assertEqual(archive(self.mem,self.sc.key),1)
        self.assertEqual(len(self.records("2026-01-02")),2)
        self.assertFalse(self.client.summaries)

    def test_replay_interrupted_file_append(self):
        self.fill(1,8)
        with self.assertRaises(OSError),patch("bot_memory.lifecycle.os.fsync",side_effect=OSError()):
            archive(self.mem,self.sc.key)
        self.assertEqual(archive(self.mem,self.sc.key),8)
        self.assertEqual(len(self.records()),8)

    def test_failure_does_not_lose_last_turn(self):
        self.fill(1,999)
        with patch.object(self.client,"complete_json",side_effect=RuntimeError("模拟超时")):
            self.assertIn("warning",self.send(1000))
        self.assertEqual(self.chat.history(self.sc)["cycle"]["rounds"],1000)
        self.send(1001)
        self.assertEqual(len(self.records()),1000)
        self.assertEqual(self.chat.history(self.sc)["cycle"]["rounds"],1)
        self.assertIn("至第950轮",self.client.answers[-1][0]["content"])
        self.assertEqual(self.client.answers[-1][1]["content"],"问题951")

    def test_model_window_does_not_reset_cycle(self):
        self.fill(1,66)
        with patch.object(self.chat,"_stream",side_effect=[WindowFull(),"好了"]):
            self.send(67)
        cycle=self.chat.history(self.sc)["cycle"]
        self.assertTrue(cycle["buffered"])
        self.assertEqual((cycle["rounds"],cycle["archived"],cycle["cycles"]),(67,0,0))
        self.send(68)
        self.assertIn("至第8轮",self.client.answers[-1][0]["content"])
        self.assertEqual(self.client.answers[-1][1]["content"],"问题9")
        self.fill(69,1000)
        self.assertTrue(compress(self.mem,self.sc.key))
        self.assertEqual([r["id"] for block in self.client.summaries for r in block["turns"]],list(range(1,951)))
        with self.mem.connection() as db:
            self.assertEqual(current(db,self.sc.key)[1][0]["content"],"问题951")

    def test_protected_tail_when_window_is_too_small(self):
        self.fill(1,50)
        with patch.object(self.chat,"_stream",side_effect=WindowFull()):
            with self.assertRaisesRegex(RuntimeError,"保留"):
                self.send(51)
        with self.mem.connection() as db:
            self.assertEqual(len(current(db,self.sc.key)[1]),100)
        self.assertFalse(self.client.summaries)

    def test_interleaved_spaces_keep_exact_pairs(self):
        other=Scope("console","另一个空间")
        self.fill(1,950)
        for i in range(951,1001):
            self.chat._write(other,str(i),"其他人","其他内容",None)
            self.chat._write(self.sc,str(i),f"原文\n{i} 🐱",f"回复 {i}",None)
        self.assertTrue(compress(self.mem,self.sc.key))
        with self.mem.connection() as db:
            state=checkpoint(db,self.sc.key)
            self.assertEqual((state["summary_id"],state["through_id"]),(950,1050))
            summary,raw=current(db,self.sc.key)
            self.assertEqual(list(summary),list(SECTIONS))
            self.assertEqual(raw,[dict(role=role,content=v) for i in range(951,1001)
                for role,v in (("user",f"原文\n{i} 🐱"),("assistant",f"回复 {i}"))])
            self.assertEqual(current(db,other.key)[0],"")
        self.assertEqual(len(self.records()),1000)

    def test_bad_structure_never_commits_and_retry_succeeds(self):
        self.fill(1,1000)
        invalid={key:[] for key in SECTIONS}
        invalid[SECTIONS[1]]=None
        with patch.object(self.client,"complete_json",side_effect=[{"summary":"旧格式"},invalid]) as mock:
            with self.assertRaises(ValueError):
                compress(self.mem,self.sc.key)
            self.assertIn("correction",json.loads(mock.call_args.args[1]))
        with self.mem.connection() as db:
            self.assertEqual(checkpoint(db,self.sc.key)["cycles"],0)
            self.assertEqual(len(current(db,self.sc.key)[1]),2000)
        self.assertTrue(compress(self.mem,self.sc.key))
        self.assertEqual(len(self.records()),1000)

    def test_empty_followup_retries_only_the_bad_chunk(self):
        self.fill(1,1000)
        empty={key:[] for key in SECTIONS}
        kept={**empty, "已达成的共识":["答复先讲结论。"]}
        attempts=[]
        def respond(system,user):
            attempts.append(json.loads(user))
            return empty if len(attempts)==2 else kept
        with patch.object(self.client,"complete_json",side_effect=respond):
            self.assertTrue(compress(self.mem,self.sc.key))
        self.assertEqual(attempts[1]["turns"],attempts[2]["turns"])
        self.assertEqual(attempts[2]["previous"],kept)
        self.assertIn("correction",attempts[2])
        with self.mem.connection() as db:
            self.assertEqual(current(db,self.sc.key)[0],kept)

    def test_recall_route_sees_the_same_summary_and_tail(self):
        self.fill(1,1000)
        self.assertTrue(compress(self.mem,self.sc.key))
        with patch.object(self.client,"complete_json",return_value={"search":False}) as route:
            self.assertFalse(self.mem.recall(self.sc,"接着说")["search"])
        data=json.loads(route.call_args.args[1])
        self.assertEqual(list(data["summary"]),list(SECTIONS))
        self.assertEqual(len(data["recent"]),100)
        self.assertEqual(data["recent"][0]["content"],"问题951")
        self.assertEqual(data["recent"][-1]["content"],"回答1000")

    def test_legacy_summary_migrates_on_next_cycle(self):
        path=self.path.parent/"legacy.db"
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TABLE dialogue_state(space TEXT PRIMARY KEY,through_id INTEGER,
                cycles INTEGER,summary TEXT,partial_id INTEGER,partial TEXT)""")
            db.execute("INSERT INTO dialogue_state VALUES(?,1000,1,'旧版文字摘要',0,'')",(self.sc.key,))
        db.close()
        self.mem=Memory(path,self.client,clock=self.clock)
        self.fill(1,2000)
        with self.mem.connection() as db:
            summary,raw=current(db,self.sc.key)
            self.assertEqual((summary,raw[0]["content"]),("旧版文字摘要","问题1001"))
        self.assertTrue(compress(self.mem,self.sc.key))
        self.assertEqual(self.client.summaries[0]["previous"],"旧版文字摘要")
        with self.mem.connection() as db:
            summary,raw=current(db,self.sc.key)
            self.assertEqual(list(summary),list(SECTIONS))
            self.assertEqual(raw[0]["content"],"问题1951")

    def test_schedule_and_approval(self):
        mem=Memory(self.path,clock=self.clock)
        app=Console(mem,demo=False)
        app.execute(dict(action="schedule",at="12:15"))
        self.chat._write(self.sc,"q","我喜欢咖啡","了解了",None)
        self.assertFalse(mem.reviewer.daily())
        self.now=self.now.replace(minute=15)
        self.assertEqual(mem.reviewer.daily()[self.sc.key]["proposed"],1)
        self.assertFalse(mem.reviewer.daily())
        self.assertEqual(len(self.records()),1)
        self.assertEqual(app.execute(dict(action="state"))["cycle"]["rounds"],1)
        drafts=app.execute(dict(action="state",view="drafts"))["items"]
        self.assertEqual(len(drafts),1)
        self.assertFalse(mem.recall(self.sc,"咖啡",True)["packet"]["evidence"])
        self.assertFalse(mem.review(self.sc)["draft_ids"])
        did=drafts[0]["id"]
        with self.assertRaises(ValueError):
            mem.decide(Scope("console","乙"),[did],accept=True)
        app.execute(dict(action="decide",ids=[did],accept=True))
        self.assertEqual(len(mem.recall(self.sc,"咖啡",True)["packet"]["evidence"]),1)
        self.chat._write(self.sc,"q2","我不喜欢咖啡了","记下了",None)
        result=app.execute(dict(action="review"))
        self.assertEqual(result["proposed"],1)
        self.assertEqual(len(self.records()),2)
        mem.decide(self.sc,result["draft_ids"],accept=False)
        self.assertFalse(mem.snapshot(self.sc)["events"][0]["superseded"])
        self.assertFalse(mem.review(self.sc)["proposed"])
        with self.assertRaises(ValueError):
            mem.decide(self.sc,result["draft_ids"],accept=True)
        self.assertEqual(mem.snapshot(self.sc)["counts"]["raw"],4)
        self.assertEqual(Console(Memory(self.path),demo=False).execute(dict(action="state"))["at"],"12:15")

    def test_partial_archive_then_complete_cycle(self):
        self.fill(1,300)
        self.assertEqual(archive(self.mem,self.sc.key),300)
        self.fill(301,999)
        self.send(1000)
        self.assertEqual([r["轮次"] for r in self.records()],list(range(1,1001)))
        self.assertEqual(self.chat.history(self.sc)["cycle"]["rounds"],0)

    def test_no_review_at_arbitrary_startup_time(self):
        mem=Memory(self.path,clock=self.clock)
        self.fill(1,1)
        self.assertFalse(mem.reviewer.daily(4,since=self.clock()-20))
        self.assertEqual(mem.snapshot(self.sc)["counts"]["pending"],2)
        self.now=datetime(2026,1,2,4,0,4)
        self.assertEqual(mem.reviewer.daily(4,since=self.clock()-20)[self.sc.key]["processed"],2)
        self.assertFalse(mem.reviewer.daily(4,since=self.clock()-20))

    def test_draft_chain_rejected_parent(self):
        mem=Memory(self.path,clock=self.clock)
        mem.record(self.sc,"user","我和小红吵架了")
        mem.record(self.sc,"user","小明来劝和")
        first,second=mem.review(self.sc)["draft_ids"]
        with self.assertRaises(ValueError):
            mem.decide(self.sc,[second],accept=True)
        mem.decide(self.sc,[first],accept=False)
        mem.decide(self.sc,[second],accept=True)
        self.assertIsNone(mem.detail(self.sc,1)["item"]["parent"])
        self.assertEqual(mem.snapshot(self.sc)["counts"]["events"],1)

    def test_archive_corruption_fails_closed(self):
        self.fill(1,1)
        archive(self.mem,self.sc.key)
        file=next((self.mem.archives/self.sc.key).glob("*.txt"))
        file.write_text(file.read_text("utf-8").replace("问题1","问题2"),encoding="utf-8")
        with self.assertRaises(ValueError):
            self.mem.review(self.sc)
        self.assertEqual(self.mem.snapshot(self.sc)["counts"]["pending"],2)

    def test_permanent_index_cannot_edit_rules(self):
        self.mem.plant(self.sc,"隐私","只在这里说")
        item={"id":1,"major":"行为规范","minor":"隐私保护"}
        llm=Scripted({"paths":[item]},{"paths":[dict(item,value="随便发")]})
        mem=Memory(self.path,llm)
        mem.review(self.sc)
        info=Console(mem,demo=False).execute(dict(action="state",view="permanent"))
        self.assertEqual(info["items"][0]["minor"],"隐私保护")
        with self.assertRaises(ValueError):
            mem.review(self.sc)
        self.assertEqual(mem.snapshot(self.sc)["permanent"],{"隐私":"只在这里说"})

    def test_directory_backtrack_and_related(self):
        for q in ["我和小红吵架了","小明来劝和","我喜欢游泳"]:
            self.mem.record(self.sc,"user",q)
        drafts=Reviewer(self.mem).run(self.sc.key)["draft_ids"]
        self.mem.decide(self.sc,drafts,accept=True)
        llm=Scripted({"ids":[1]},{"ids":[1]},
                     {"ids":[1],"open":[2],"more":[2],"uncertain":False},
                     {"ids":[3]},{"ids":[2,3],"uncertain":False})
        mem=Memory(self.path,llm)
        res=mem.recall(self.sc,"那天发生了什么？",True)
        self.assertEqual([e["id"] for e in res["packet"]["evidence"]],[1,2,3])
        self.assertNotIn("小红",str(llm.calls[0][1]))
        self.assertNotIn("游泳",str(llm.calls[1][1]))
        self.assertNotIn("quote",llm.calls[1][1]["titles"][0])
        self.assertEqual(llm.calls[2][1]["details"][0]["quote"],"我和小红吵架了")
        self.assertEqual(len(llm.calls[2][1]["related"]),1)


if __name__=="__main__":
    unittest.main()
