"""动态目录、跨页承接以及结构调整测试。只使用临时数据库。"""
import json
import tempfile
import unittest
from pathlib import Path

from app import Console
from bot_memory import Memory, Scope
from bot_memory.review_index import history_index
from bot_memory.storage import append_event, encode
from bot_memory.review import validate
from test_memory import Scripted, event, batch


class Selector:
    """脚本只认给出的目录与标题。记录每一页，检查是否错误截断或泄漏。"""
    model="测试模型"

    def __init__(self):
        self.calls=[]

    def complete_json(self,system,user):
        data=json.loads(user)
        self.calls.append(data)
        if "folders" in data:
            return {"ids":[r["id"] for r in data["folders"] if r["major"] in ("人际","人际关系")]}
        if "titles" in data:
            return {"ids":[r["id"] for r in data["titles"] if "小红" in r["title"]]}
        if "targets" in data:
            return {"moves":[]}
        row=data["new"][0]
        return batch(row["id"],event(row["content"],parent=data["existing"][0]["id"]))


class Organization(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/"test.db"
        self.mem=Memory(self.path)
        self.scope=Scope("console","我的空间")

    def seed(self,rows,scope=None):
        space=(scope or self.scope).key
        with self.mem.connection(True) as db:
            for text,parent,major in rows:
                rawid=db.execute("INSERT INTO raw(space,role,content,ts) VALUES(?,?,?,?)",
                                 (space,"user",text,1234567890)).lastrowid
                raw=dict(id=rawid,role="user",content=text,ts=1234567890)
                spec=validate(raw,event(text,parent=parent,major=major,tree=text[:35]),{parent})
                append_event(db,space,raw,spec,raw["ts"])
                db.execute("INSERT INTO reviewed VALUES(?,?,?)",(rawid,raw["ts"],"测试"))

    def reorganize(self,moves):
        m=Memory(self.path,Scripted({"moves":moves},{"moves":moves}))
        return Console(m,demo=False).execute({"action":"reorganize"})["draft_ids"]

    def test_oldest_after_many_pages(self):
        self.seed([("和小红为了摄影展争执",None,"人际")])
        self.seed([("无关事件"+str(i),None,"人际") for i in range(650)])
        self.seed([("别的目录不应出现",None,"运动")])
        self.seed([("别的空间不应出现",None,"人际")],Scope("console","乙"))
        model=Selector()
        m=Memory(self.path,model)
        m.record(self.scope,"user","那两幅画我俩都同意展出了")
        draft=m.review(self.scope)["draft_ids"]
        self.assertFalse(any("别的空间不应出现" in encode(x) for x in model.calls))
        self.assertFalse(any("别的目录不应出现" in encode(x.get("titles",[])) for x in model.calls))
        self.assertNotIn("小红",encode(model.calls[0]["folders"]))
        pages=[d["titles"] for d in model.calls if "titles" in d]
        self.assertGreater(len(pages),1)
        self.assertEqual({e["id"] for page in pages for e in page},set(range(1,652)))
        self.assertTrue(all("quote" not in e for page in pages for e in page))
        self.assertEqual([r["id"] for r in model.calls[-1]["existing"]],[1])
        new=m.decide(self.scope,draft,accept=True)["ids"][0]
        self.assertEqual(m.detail(self.scope,new)["item"]["parent"],1)

    def test_old_pending_and_offline(self):
        for text in ["我和小红吵架了"]+["记录"+str(i) for i in range(170)]:
            self.mem.record(self.scope,"user",text)
        ids=self.mem.review(self.scope)["draft_ids"]
        model=Selector()
        m=Memory(self.path,model)
        m.record(self.scope,"user","后来和解了")
        end=m.review(self.scope)["draft_ids"]
        self.assertEqual(model.calls[-1]["existing"][0]["id"],-ids[0])
        self.assertEqual(m.snapshot(self.scope)["counts"]["events"],0)
        self.assertEqual(m.decide(self.scope,ids+end,accept=True)["created"],172)
        self.assertEqual(m.detail(self.scope,172)["item"]["parent"],1)

    def test_offline_old_confirmed(self):
        self.mem.record(self.scope,"user","我和小红吵架了")
        self.mem.decide(self.scope,self.mem.review(self.scope)["draft_ids"],accept=True)
        self.seed([("打球"+str(i),None,"运动") for i in range(150)])
        self.mem.record(self.scope,"user","后来我和小红和好了")
        self.mem.review(self.scope)
        self.assertEqual(self.mem.drafts(self.scope)[0]["spec"]["parent"],1)

    def test_reorganize_covers_all_pages(self):
        self.seed([("打球"+str(i),None,"运动") for i in range(245)])
        model=Selector()
        m=Memory(self.path,model)
        info=m.reorganize(self.scope)
        self.assertEqual((info["processed"],info["proposed"]),(245,0))
        self.assertEqual([r["id"] for d in model.calls if "targets" in d for r in d["targets"]],
                         list(range(1,246)))

    def test_full_scan_looks_up_earlier_page_on_demand(self):
        self.seed([("小红与我争执",None,"人际")])
        self.seed([("跑步"+str(i),None,"运动") for i in range(200)])
        self.seed([("小红和我终于和好了",None,"运动后续")])

        class Followup(Selector):
            def complete_json(self,system,user):
                data=json.loads(user)
                if any(r["id"]==202 for r in data.get("targets",[])):
                    if data.get("can_lookup"):
                        return {"lookup":[202],"moves":[]}
                    return {"moves":[{"id":202,"parent":data["existing"][0]["id"]}]}
                return super().complete_json(system,user)

        m=Memory(self.path,Followup())
        info=m.reorganize(self.scope)
        self.assertEqual(info["proposed"],1)
        m.decide(self.scope,info["draft_ids"],accept=True)
        self.assertEqual(m.detail(self.scope,202)["item"]["parent"],1)
        self.assertIsNone(m.reviewer.progress(self.scope.key))

    def test_directory_pages_are_all_considered(self):
        self.seed([("晨跑"+str(i),None,"A"*22+str(i)) for i in range(600)])
        self.seed([("和小红争执",None,"人际")])
        m=Memory(self.path,Selector())
        m.record(self.scope,"user","我和小红又说话了")
        m.review(self.scope)
        folders=[c["folders"] for c in m.client.calls if "folders" in c]
        self.assertGreater(len(folders),1)
        self.assertEqual(sum(map(len,folders)),601)
        self.assertEqual(m.drafts(self.scope)[0]["spec"]["parent"],601)

    def test_merge_split_and_reindex(self):
        self.seed([("摄影展",None,"人际"),("作品调解",None,"人际"),
                   ("面包",2,"人际"),("酵母",3,"人际")])
        ids=self.reorganize([{"id":2,"parent":1,"reason":"同一次争执"},
                             {"id":3,"parent":None,"tree":"烘焙练习","major":"日常","minor":"烘焙"}])
        self.assertEqual(len(ids),2)
        self.assertEqual(self.mem.detail(self.scope,3)["item"]["parent"],2)
        self.assertEqual(self.mem.detail(self.scope,3)["moves"],[])
        self.assertEqual(self.mem.drafts(self.scope)[0]["spec"]["adjust"]["old"]["count"],3)
        with self.mem.connection() as db:
            self.assertEqual(sum(map(len,history_index(db,self.scope.key).values())),4)
        result=self.mem.decide(self.scope,ids,accept=True)
        self.assertEqual((result["created"],result["adjusted"]),(0,2))
        data=Memory(self.path).detail(self.scope,3)
        self.assertEqual([(n["id"],n["parent"]) for n in data["nodes"]],[(3,None),(4,3)])
        self.assertEqual(data["item"]["major"],"日常")
        self.assertEqual(data["raw"]["content"],"面包")
        self.assertEqual(len(data["moves"]),1)
        self.assertEqual(self.mem.detail(self.scope,2)["item"]["parent"],1)
        self.assertEqual(self.mem.detail(self.scope,4)["item"]["tree"],"烘焙练习")
        self.assertEqual(self.mem.detail(self.scope,4)["branches"][-1]["branch"],3)
        self.assertEqual(self.mem.snapshot(self.scope)["counts"]["trees"],2)
        self.assertTrue(self.mem.recall(self.scope,"烘焙练习",True)["packet"]["evidence"])

    def test_reparent_preserves_children_and_rejection(self):
        self.seed([("起点",None,"人际"),("中间",1,"人际"),("岔路",1,"人际"),("后续",3,"人际")])
        a,b=self.reorganize([{"id":3,"parent":2},{"id":4,"major":"娱乐","minor":"塔防"}])
        self.mem.decide(self.scope,[a],accept=True)
        self.mem.decide(self.scope,[b],accept=False)
        self.assertEqual([n["parent"] for n in self.mem.detail(self.scope,1)["nodes"]],
                         [None,1,2,3])
        self.assertEqual(self.mem.detail(self.scope,4)["item"]["major"],"人际")
        self.assertEqual(self.mem.snapshot(self.scope)["counts"]["events"],4)

    def test_invalid_tree_edits_are_atomic(self):
        self.seed([("甲",None,"人际"),("乙",1,"人际")])
        self.seed([("丙",None,"人际")],Scope("console","他人"))
        for change in ({"id":1,"parent":1},{"id":1,"parent":2},{"id":2,"parent":3},
                       {"id":3,"major":"新","minor":"类"},{"id":2,"quote":"改写"},
                       {"id":2,"parent":False},{"id":2,"parent":None}):
            with self.assertRaises(ValueError):
                self.reorganize([{"id":1,"major":"新","minor":"类"},change])
            self.assertFalse(self.mem.drafts(self.scope))
        self.assertEqual(self.mem.detail(self.scope,2)["item"]["parent"],1)

    def test_do_not_move_unseen_descendants(self):
        self.seed([("甲",None,"人际"),("乙",None,"人际")])
        ids=self.reorganize([{"id":2,"parent":1}])
        self.seed([("后续",2,"人际")])
        with self.assertRaisesRegex(ValueError,"已经变化"):
            self.mem.decide(self.scope,ids,accept=True)
        self.assertIsNone(self.mem.detail(self.scope,2)["item"]["parent"])
        self.mem.decide(self.scope,ids,accept=False)

    def test_review_proposes_only_and_keeps_original(self):
        self.seed([("游戏",None,"游戏")])
        rid=self.mem.record(self.scope,"user","说的是塔防游戏")
        model=Scripted(batch(rid,event("说的是塔防游戏"),[{"id":1,"major":"娱乐","minor":"塔防"}]))
        m=Memory(self.path,model)
        ids=m.review(self.scope)["draft_ids"]
        self.assertEqual(len(ids),2)
        self.assertEqual(m.detail(self.scope,1)["item"]["major"],"游戏")
        m.decide(self.scope,ids,accept=False)
        self.assertEqual(m.detail(self.scope,1)["moves"],[])
        self.assertFalse(m.drafts(self.scope))
