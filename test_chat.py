import tempfile
import unittest
from pathlib import Path

from app import Console
from bot_memory import Memory, Scope
from bot_memory.review import Reviewer


class Client:
    model="fake"

    def __init__(self):
        self.streams=[]
        self.calls=[]

    def stream_text(self,messages):
        self.calls.append(messages)
        for entry in self.streams.pop(0):
            if isinstance(entry,Exception):
                raise entry
            yield entry

    def complete_json(self,system,user):
        return {"ids":[1],"uncertain":False}


class ChatTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.client=Client()
        self.mem=Memory(Path(tmp.name)/"test.db",self.client)
        self.app=Console(self.mem)
        self.sc=Scope("console","我的空间")
        self.events=[]
        self.msg=dict(action="chat",text="你好",nonce="a")

    def emit(self,kind,data):
        self.events.append((kind,data))

    def test_no_duplicate(self):
        self.client.streams=[["你","好！"]]
        turn=self.app.execute(self.msg,self.emit)
        self.assertEqual(turn["answer"],"你好！")
        self.assertEqual(turn,self.app.execute(self.msg))
        self.assertEqual(self.mem.snapshot(self.sc)["counts"]["pending"],2)
        self.assertEqual(len(self.client.calls),1)
        self.assertEqual(self.app.execute({"action":"chat_history"})["turns"],[turn])
        with self.assertRaises(ValueError):
            self.app.execute(dict(self.msg,text="不同内容"))

    def test_reference(self):
        self.mem.record(self.sc,"user","我喜欢钓鱼")
        self.mem.record(self.sc,"user","我家在杭州")
        staged=Reviewer(self.mem).run(self.sc.key)
        self.mem.decide(self.sc,staged["draft_ids"],accept=True)
        self.client.streams=[["@RE","CALL ","钓鱼"],["你喜欢钓鱼。"]]
        turn=self.app.execute(dict(self.msg,text="我喜欢什么？"),self.emit)
        self.assertEqual(turn["refs"],[1])
        self.assertNotIn("杭州",str(self.client.calls))
        self.assertEqual([x for k,x in self.events if k=="delta"],["你喜欢钓鱼。"])

    def test_context_and_isolation(self):
        self.mem.plant(self.sc,"称呼","小明")
        self.client.streams=[["你好小明"],["没错"],["你好"]]
        self.app.execute(self.msg)
        self.app.execute(dict(self.msg,text="再说一次",nonce="b"))
        self.app.execute(dict(action="create",space="空白"))
        self.app.execute(dict(self.msg,space="空白"))
        self.assertIn("你好小明",str(self.client.calls[1]))
        self.assertNotIn("小明",str(self.client.calls[2]))
        self.assertEqual(len(self.app.execute(dict(action="chat_history",space="空白"))["turns"]),1)

    def test_interruption(self):
        self.client.streams=[["半截",OSError()],["完整回答"]]
        with self.assertRaises(RuntimeError):
            self.app.execute(self.msg)
        self.assertEqual(self.mem.snapshot(self.sc)["counts"]["raw"],0)
        self.assertEqual(self.app.execute(self.msg)["answer"],"完整回答")


if __name__=="__main__":
    unittest.main()
