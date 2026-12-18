"""独立记忆系统，所有入口显式传入数据空间。"""
import re

from .models import JsonChat, ROUTE, ask, configured_client
from .retrieval import SearchAgent
from .review import Reviewer
from .storage import Scope, Store, clean, rules

__all__ = ["Memory", "Scope", "JsonChat", "configured_client"]


class Memory(Store):
    def __init__(self, path, client=None, **kwargs):
        super().__init__(path, **kwargs)
        self.client = client
        self.reviewer = Reviewer(self,client)
        self.search_agent = SearchAgent(self,client)

    def review(self,scope, **kwargs):
        return self.reviewer.run(scope.key,**kwargs)

    def recall(self,scope,text,force=False):
        """只读测试。默认按需唤醒，force=True 跳过路由，始终检索。"""
        text = clean(text,1000)
        with self.connection() as db:
            fixed = rules(db,scope.key)
            recent = [dict(r) for r in db.execute("""SELECT role,substr(content,1,300) AS text
                    FROM raw WHERE space=? ORDER BY id DESC LIMIT 5""",(scope.key,))][::-1]
            pending = db.execute("SELECT count(*) FROM pending WHERE space=?",(scope.key,)).fetchone()[0]
        query = text
        if force:
            needed = True
        elif self.client:
            route = ask(self.client, ROUTE, {"permanent":fixed,"recent":recent,"message":text})
            needed = route.get("search")
            if type(needed) is not bool:
                raise ValueError("路由结果缺少布尔值 search")
            if needed:
                query = clean(route.get("query"),400)
        else:
            needed = not bool(re.fullmatch(r"你好|早上好|晚安|哈+|谢谢|[0-9+×*/÷= \-]+",text.rstrip("啊呀～！。!?？")))
        result = (self.search_agent.search(scope,query,text) if needed else
                  {"packet":None, "rounds":[]})
        return dict(result, search=needed, pending=pending, permanent=fixed)
