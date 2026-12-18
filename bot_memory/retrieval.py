"""临时目录检索。所有已打开的路径和正文均局限在一次调用内。"""
from datetime import datetime

from .models import ask, FOLDERS, TITLES, SEARCH
from .storage import by_ids, encode, rule_index, rules

# 模型窗口保护按字数分页。目录和标题逐页读完，不按关键词截取。
PAGE = 24000
MAX_PACKET = 12000


def display_time(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="minutes")


def pages(items):
    page, size = [], 0
    for item in items:
        length = len(encode(item))+1
        if page and size+length>PAGE:
            yield page
            page, size = [], 0
        page.append(item)
        size+=length
    if page:
        yield page


def checked(answer, allowed, key="ids"):
    values = answer.get(key, [] if key!="ids" else None)
    if not isinstance(values,list) or any(type(v) is not int or v not in allowed for v in values):
        raise ValueError("检索返回了范围外的目录或事件编号")
    return list(dict.fromkeys(values))


def folders(db, space):
    paths = [("动态层",r[0],r[1]) for r in db.execute(
        "SELECT DISTINCT major,minor FROM catalog WHERE space=? ORDER BY major,minor",(space,))]
    fixed = {-r["id"]:r for r in rule_index(db,space)}
    paths.extend(sorted({("永固层",r["major"],r["minor"]) for r in fixed.values()}))
    return {i:dict(id=i,layer=a,major=b,minor=c) for i,(a,b,c) in enumerate(paths,1)}, fixed


def titles(db,space,paths,fixed,history):
    for path in paths:
        major,minor=path["major"],path["minor"]
        if path["layer"]=="永固层":
            for i,r in fixed.items():
                if (r["major"],r["minor"])==(major,minor):
                    yield dict(id=i,title=r["name"],folder=path["id"])
            continue
        for r in db.execute("""SELECT e.id,e.summary,e.ts,c.superseded FROM catalog c
            JOIN events e ON e.id=c.event_id AND e.space=c.space
            WHERE c.space=? AND c.major=? AND c.minor=? AND (? OR c.superseded IS NULL)
            ORDER BY e.id DESC""",(space,major,minor,history)):
            yield dict(id=r["id"],title=r["summary"],folder=path["id"],time=display_time(r["ts"]),
                       historical=bool(r["superseded"]))


def visible(e,active,history):
    return e["fact_key"] not in active and (history or not e["superseded"])


def related_titles(db,space,events,seen,history):
    rows=[]
    for tree_id in {e["tree_id"] for e in events}:
        rows.extend(db.execute("SELECT event_id FROM catalog WHERE space=? AND tree_id=?",
                               (space,tree_id)))
    for e in events:
        rows.extend(db.execute("""SELECT CASE WHEN source=? THEN target ELSE source END
             FROM links WHERE space=? AND (source=? OR target=?)""",(e["id"],space,e["id"],e["id"])))
    remaining=list(dict.fromkeys(r[0] for r in rows if r[0] not in seen))
    for i in range(0,len(remaining),400):
        ids=remaining[i:i+400]
        marks=",".join("?"*len(ids))
        for r in db.execute(f"""SELECT e.id,e.summary,t.title FROM events e JOIN catalog c
            ON c.event_id=e.id JOIN trees t ON t.id=c.tree_id
            WHERE e.space=? AND (? OR c.superseded IS NULL) AND e.id IN ({marks})""",
            (space,history,*ids)):
            yield dict(id=r[0],title=r[1],tree=r[2])


def detail_rows(db,space,ids,fixed,history):
    active=rules(db,space)
    for i in range(0,len(ids),400):
        block=ids[i:i+400]
        found=by_ids(db,space,[x for x in block if x>0])
        for eid in block:
            if eid<0:
                r=fixed[eid]
                if active.get(r["name"])==r["value"]:
                    yield dict(id=eid,kind="永固",title=r["name"],quote=r["value"])
            elif eid in found and visible(found[eid],active,history):
                e=found[eid]
                yield dict(id=eid,role=e["role"],time=display_time(e["ts"]),kind=e["kind"],
                           title=e["summary"],quote=e["quote"],confidence=e["confidence"],
                           historical=bool(e["superseded"]),tree=e["tree"],parent=e["parent"],
                           key=e["fact_key"],value=e["fact_value"])


class SearchAgent:
    def __init__(self,store,client=None):
        self.store,self.client=store,client

    def search(self,scope,query,question=None):
        if self.client is None:
            # 无模型时只能演示本地查询，线上聊天绝不自动降级到该路径。
            from .offline import lookup
            return lookup(self.store,scope,query,question)
        space=scope.key
        task={"question":question or query,"goal":query}
        with self.store.connection() as db:
            index,fixed=folders(db,space)
        pending,visited,seen,selected = set(),set(),set(),[]
        trace,notes=[],[]
        history,uncertain=False,False
        for page in pages(index.values()):
            result=ask(self.client,FOLDERS,dict(task,folders=page))
            pending.update(checked(result,{d["id"] for d in page}))
            history |= result.get("history") is True
        trace.append(dict(step="查看目录",candidates=len(index),chosen=sorted(pending)))
        opening=set()
        # 只打开模型主动选择的目录、事件和关联项。历史正文不发回主对话。
        for _ in range(6):
            if not pending and not opening:
                break
            visited.update(pending)
            paths=[index[i] for i in sorted(pending)]
            pending.clear()
            with self.store.connection() as db:
                names=list(titles(db,space,paths,fixed,history))
            for page in pages(names):
                result=ask(self.client,TITLES,dict(task,titles=page,clues=notes[-3:]))
                opening.update(checked(result,{r["id"] for r in page}))
            if paths:
                trace.append(dict(step="查看事件名",candidates=len(names),paths=paths))
            opening-=seen
            seen.update(opening)
            remaining=[r for i,r in index.items() if i not in visited]
            with self.store.connection() as db:
                details=list(detail_rows(db,space,sorted(opening),fixed,history))
            opening.clear()
            for page in pages(details):
                with self.store.connection() as db:
                    events=by_ids(db,space,[e["id"] for e in page if e["id"]>0])
                    related=list(related_titles(db,space,events.values(),seen,history))
                for extra in pages(related) if related else [[]]:
                    available=remaining if len(encode(remaining))<=PAGE else []
                    result=ask(self.client,SEARCH,dict(task,details=page,related=extra,
                               folders=available,clues=notes[-3:]))
                    chosen=checked(result,{e["id"] for e in page})
                    selected.extend(chosen)
                    opening.update(checked(result,{e["id"] for e in extra},"open"))
                    pending.update(checked(result,{p["id"] for p in available},"more"))
                    if chosen:
                        uncertain |= result.get("uncertain") is not False
                        if isinstance(result.get("note"),str) and result["note"].strip():
                            notes.append(result["note"][:500])
            trace.append(dict(step="核对正文",candidates=len(details)))
        # 接收前用数据库重新校验，防止检索期间规则变更或动态事实被替代。
        selected=list(dict.fromkeys(selected))
        with self.store.connection() as db:
            rows=list(detail_rows(db,space,selected,fixed,history))
            unchanged=rules(db,space)=={r["name"]:r["value"] for r in fixed.values()}
        evidence=[]
        packet=dict(uncertain=uncertain or not rows or bool(pending or opening),evidence=evidence)
        if len(rows)==len(selected) and unchanged and notes:
            packet["note"]="\n".join(notes)[:1500]
        for row in rows:
            if row["id"]<0:
                continue  # 永固规则已经完整传给主 Agent
            evidence.append(row)
            if len(encode(packet))>MAX_PACKET:
                evidence.pop()
                packet["uncertain"]=True
                break
        return {"packet":packet,"rounds":trace}
