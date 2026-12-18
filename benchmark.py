"""本地检索基准。只使用独立临时数据库，不会读取个人数据或连接网络。"""
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from statistics import median

from bot_memory import Memory, Scope
from bot_memory.storage import append_event
from bot_memory.review import validate


def run():
    with TemporaryDirectory(dir=Path(__file__).parent) as tmp:
        scope=Scope("测试","合成数据")
        mem=Memory(Path(tmp)/"benchmark.sqlite3")
        print("正在写入 50000 条合成事件…",flush=True)
        with mem.connection(True) as db:
            for i in range(50000):
                text="小红在百合书店借了一本画册" if i==0 else f"周末在家看了第{i}集电视剧"
                now=time.time()
                rid=db.execute("INSERT INTO raw(space,role,content,ts) VALUES(?,?,?,?)",
                               (scope.key,"user",text,now)).lastrowid
                row=dict(id=rid,content=text,role="user",ts=now)
                spec=validate(row,dict(quote=text,summary=text,major="生活",minor="其他",
                                       kind="事件",tree=text),set())
                append_event(db,scope.key,row,spec,now)
                db.execute("INSERT INTO reviewed VALUES(?,?,?)",(rid,now,"合成数据"))
        for term,expected in [("百合书店",[1]),("小红借的画册",[1]),("第1234集",[1235]),
                              ("电视剧",None),("下雨天",[]),("我又和她吵架了",[])]:
            elapsed=[]
            for _ in range(5):
                t=time.perf_counter()
                result=mem.recall(scope,term)
                elapsed.append((time.perf_counter()-t)*1000)
            ids=[e["id"] for e in result["packet"]["evidence"]]
            print(f"{term} | 5 次中位耗时 {median(elapsed):.1f} ms | 返回编号 {ids}")
            if expected is not None and ids!=expected:
                raise AssertionError(f"预期编号 {expected}，实际 {ids}")


if __name__=="__main__":
    run()
