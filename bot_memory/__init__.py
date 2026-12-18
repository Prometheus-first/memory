"""独立记忆系统，所有入口显式传入数据空间。"""
import re

from .models import JsonChat, ROUTE, ask, configured_client
from .retrieval import SearchAgent
from .review import Reviewer, decide, draft_list
from .lifecycle import current
from .storage import Scope, Store, clean, rules

__all__ = ["Memory", "Scope", "JsonChat", "configured_client"]


class Memory(Store):
    def __init__(self, path, client=None, **kwargs):
        super().__init__(path, **kwargs)
        self.client = client
        self.reviewer = Reviewer(self,client)

    @property
    def search_agent(self):
        return SearchAgent(self,self.client)

    def review(self,scope, **kwargs):
        return self.reviewer.run(scope.key,**kwargs)

    def reorganize(self,scope):
        """对动态层已入库事件做全量检查，只生成待审核的结构调整。"""
        return self.reviewer.run(scope.key,reorganize=True)

    def drafts(self,scope,offset=0,limit=30):
        with self.connection() as db:
            return draft_list(db,scope.key,offset,limit)

    def decide(self,scope,ids,*,accept):
        return decide(self,scope.key,ids,accept)

    def recall(self,scope,text,force=False):
        """只读测试。默认按需唤醒，force=True 跳过路由，始终检索。"""
        text = clean(text,1000)
        with self.connection() as db:
            fixed = rules(db,scope.key)
            summary,recent = current(db,scope.key)
            pending = db.execute("SELECT count(*) FROM pending WHERE space=?",(scope.key,)).fetchone()[0]
        query = text
        if force:
            needed = True
        elif self.client:
            route = ask(self.client, ROUTE, {"permanent":fixed,"summary":summary,"recent":recent,"message":text})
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
