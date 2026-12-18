"""整理专用的动态目录。负编号只在整理阶段表示待审事件，不能进入聊天检索。"""
import json
from collections import defaultdict

from .models import ask
from .retrieval import PAGE, checked, display_time, pages
from .storage import by_ids, encode


FIND_PATHS = """你在为记忆整理选择历史目录。依据 task 里的消息或待整理事件，从 folders
找可能包含同一件事的前因后果、曾用分类、同一偏好或需要重新归类的目录。可跨大类，
留意含义、别名及指代，不要求字面一致。只看本页，返回 {"ids":[目录编号]}，可以为空。"""
FIND_EVENTS = """在给定目录的事件名中，选择最有助于整理 task 的事件。优先同一件事的前因、
后续、旧称、更正及涉及分类调整的事件。不能只因同一个人就判定同一件事。
编号负数表示待审事件，保留正负号。按相关性返回 {"ids":[事件编号]}，只选本页，最多 16 个。
没有相关事件返回空数组，不凑数。"""


def _select(client, prompt, task, field, page, limit=None):
    payload = {"task":task, field:page}
    allowed = {row["id"] for row in page}
    for attempt in range(2):
        try:
            ids = checked(ask(client, prompt, payload), allowed)
            if limit and len(ids)>limit:
                raise ValueError(f"本页最多选择 {limit} 条相关事件")
            return ids
        except ValueError as exc:
            if attempt:
                raise
            payload["correction"] = str(exc)


def history_index(db, space, include_drafts=True):
    """只读取目录和事件标题。按路径分组，正文在选完标题后按编号读取。"""
    index = defaultdict(list)
    for r in db.execute("""SELECT c.major,c.minor,c.event_id,e.summary,t.title,c.parent
             FROM catalog c JOIN events e ON e.id=c.event_id AND e.space=c.space
             JOIN trees t ON t.id=c.tree_id AND t.space=c.space
             WHERE c.space=? ORDER BY c.major,c.minor,c.tree_id,c.event_id""",(space,)):
        index[(r[0],r[1])].append(dict(id=r[2],title=r[3],tree=r[4],parent=r[5]))
    if include_drafts:
        for r in db.execute("""SELECT id,spec FROM drafts WHERE space=? AND status='待确认'
                               ORDER BY id""",(space,)):
            d=json.loads(r["spec"])
            if "adjust" not in d:
                index[(d["major"],d["minor"])].append(
                    dict(id=-r["id"],title=d["summary"],tree=d["tree"],parent=d["parent"]))
    return index


def details(db, space, ids):
    """仅读取已选的摘录，已被拒绝或已处理的候选不能冒充当前候选。"""
    result={}
    for start in range(0,len(ids),400):
        block=ids[start:start+400]
        for eid,e in by_ids(db,space,[n for n in block if n>0]).items():
            result[eid]=dict(id=eid,summary=e["summary"],major=e["major"],minor=e["minor"],
                key=e["fact_key"],value=e["fact_value"],tree=e["tree"],parent=e["parent"],
                state=e["tree_state"],time=display_time(e["ts"]),historical=bool(e["superseded"]),
                role=e["role"],quote=e["quote"])
        pending=[-n for n in block if n<0]
        if pending:
            marks=",".join("?" for _ in pending)
            for r in db.execute(f"""SELECT d.id,d.spec,r.role,r.ts FROM drafts d JOIN raw r
                    ON r.id=d.raw_id AND r.space=d.space WHERE d.space=? AND d.status='待确认'
                    AND d.id IN ({marks})""",(space,*pending)):
                e=json.loads(r["spec"])
                if "adjust" in e:
                    continue
                row={k:e[k] for k in ("summary","major","minor","key","value","tree","parent","state","quote")}
                result[-r["id"]]=dict(row,id=-r["id"],role=r["role"],time=display_time(r["ts"]))
    return [result[n] for n in ids if n in result]


def _narrow(client, task, titles):
    """分层归并不同页选出的标题，避免第一批或最后一批吞掉其他页的名额。"""
    while titles:
        chosen=[]
        for page in pages(titles):
            ids=_select(client,FIND_EVENTS,task,"titles",page,16)
            lookup={r["id"]:r for r in page}
            chosen.extend(lookup[n] for n in ids)
        if len(chosen)<=16:
            return [r["id"] for r in chosen]
        if len(chosen)>=len(titles):
            raise ValueError("标题筛选没有缩小范围，请检查标题长度后重试")
        titles=chosen
    return []


def context(store, client, space, task, index, exclude=()):
    """小库直接提供全部事件。超出单页后，先浏览完整目录，再逐页选择事件名。"""
    paths=list(index)
    skip=set(exclude)
    if sum(map(len,index.values()))-len(skip)<=PAGE//150:
        ids=[e["id"] for group in index.values() for e in group if e["id"] not in skip]
        with store.connection() as db:
            items=details(db,space,ids)
        if len(encode(items))+len(encode(paths))<=PAGE:
            return paths,items
    folders=[dict(id=i,major=p[0],minor=p[1],count=len(index[p])) for i,p in enumerate(paths,1)]
    chosen=[]
    for page in pages(folders):
        chosen.extend(_select(client,FIND_PATHS,task,"folders",page))
    picked=[paths[i-1] for i in chosen]
    titles=[dict(e,major=p[0],minor=p[1]) for p in picked for e in index[p] if e["id"] not in skip]
    ids=_narrow(client,task,titles)
    with store.connection() as db:
        items=details(db,space,ids)
    if len(encode(paths))>PAGE:
        paths=list(dict.fromkeys((r["major"],r["minor"]) for r in items))
    return paths,items
