"""增量整理。模型只输出建议，权限、可见 id、来源和事务边界由程序约束。"""
from __future__ import annotations

import math
import re
from datetime import datetime

from .models import REVIEW, ask
from .retrieval import brief, candidates, display_time
from .storage import append_event, clean, move, normalized

KINDS = {"陈述","事件","计划","情绪","假设","推断","反馈","承诺","经验"}
STATES = {"进行中","等待","休眠","结束","待确认"}
UNCERTAIN = re.compile(r"假如|如果|要是|万一|要有|假设|听说|据说|好像|可能|开玩笑|也许|[?？]")
CONFLICT = re.compile("争吵|吵架|吵了|打架|劝和|争执|闹矛盾|和好|和解|吵起来")
ACK = re.compile(r"^(?:哈+|呵+|哦+|好[的呀吧]?|嗯+|谢谢|收到|早上好|晚安|你好|再见|在吗)[啊呀～。！!？? ]*$")
BATCH = 6


def validate(raw, event, allowed):
    if not isinstance(event,dict):
        raise ValueError("事件不是对象")
    kind = event.get("kind")
    if kind not in KINDS:
        raise ValueError("未知的记忆类型")
    quote = clean(event.get("quote"),220)
    if quote not in raw["content"]:
        raise ValueError("证据不是原消息的连续原文，未提交本批次")
    if kind=="陈述" and UNCERTAIN.search(raw["content"]):
        kind = "假设"
    fact = normalized(clean(event.get("key") or "",64,required=False))
    value = clean(event.get("value") or "",128,required=False)
    if kind!="陈述" or raw["role"]!="user" or not fact or not value:
        fact = value = ""
    data = dict(kind=kind,summary=clean(event.get("summary"),120), quote=quote,
                key=fact,value=value,major=clean(event.get("major"),32),
                minor=clean(event.get("minor"),32),tree=clean(event.get("tree"),64),
                state=event.get("state","进行中"),labels={})
    if data["state"] not in STATES:
        raise ValueError("未知的事件树状态")
    for name,default in (("importance",.5),("emotion",.2),("impact",.4),("confidence",.7)):
        score = event.get(name, default)
        if type(score) not in (float,int) or not math.isfinite(score) or not 0<=score<=1:
            raise ValueError("记忆分数必须在 0 和 1 之间")
        data[name] = score
    if kind in ("假设","推断","经验"):
        data["confidence"] = min(.55, data["confidence"])
    for name,values in (event.get("labels") or {}).items():
        if not isinstance(values,list):
            raise ValueError("索引标签必须为数组")
        if values and len(data["labels"])<8:
            data["labels"][clean(name,16)] = [clean(v,40) for v in values[:8]]
    parent, related = event.get("parent"), event.get("related",[])
    if not isinstance(related,list) or len(related)>8:
        raise ValueError("关联列表有误")
    refs = related + ([] if parent is None else [parent])
    if any(type(x) is not int or x not in allowed for x in refs):
        raise ValueError("事件不在本次可关联的范围内")
    data.update(parent=parent,related=related)
    return data


def local_review(rows, existing):
    """无模型时的小范围规则演示，只对可识别的中文表述做有限抽取。"""
    result, batch = [], []
    for row in rows:
        text = row["content"].strip()
        out = []
        result.append({"raw_id":row["id"],"events":out})
        if ACK.fullmatch(text) or not text:
            continue
        event = dict(quote=text[:220],summary=text[:120],major="日常记录",
                     minor="其他",tree=text[:32],labels={},kind="事件",confidence=.75)
        if UNCERTAIN.search(text):
            event.update(kind="假设",major="待辨别",minor="假设与转述",state="待确认")
        elif row["role"]=="assistant":
            if not re.search("答应|我会|我保证|我记得要",text):
                continue
            event.update(kind="承诺",major="自身成长",minor="承诺",state="等待")
        elif CONFLICT.search(text):
            people = re.findall(r"小[\u4e00-\u9fa5]|阿[\u4e00-\u9fa5]",text)
            rels = [v for v in ("女朋友","男朋友","同事","朋友") if v in text]
            event.update(major="人际关系",minor="争执与和解",importance=.8,emotion=.85,
                         tree=(people[0] if people else "未确认人物")+"的争执",
                         labels={"人物":people,"关系":rels,"行为":CONFLICT.findall(text)},
                         state="结束" if re.search("和解|和好了",text) else "进行中")
            if re.search(r"她|他|这次|劝和|后来|接着|之后|终于|和好|和解|又|打架",text):
                def could_follow(x):
                    named = x.get("labels",{}).get("人物",[])
                    return (x["minor"]=="争执与和解" and x["state"]!="结束"
                            and (not people or bool(set(people)&set(named)) or "劝和" in text))
                roots = {}
                for r in batch:
                    if r["minor"]=="争执与和解":
                        roots[r["id"]] = roots.get(r.get("parent_raw"),r["id"])
                open_roots = {roots[r["id"]] for r in batch if could_follow(r)}
                earlier = next((r for r in reversed(batch) if could_follow(r)),None)
                possible = [e for e in existing if could_follow(dict(e,state=e["tree_state"]))]
                if len(open_roots)>1:
                    event["state"] = "待确认"
                elif earlier and not any(e["state"]=="结束" and e["id"]>earlier["id"] for e in batch):
                    event["parent_raw"] = earlier["id"]
                elif len({e["tree_id"] for e in possible})==1:
                    event["parent"] = max(e["id"] for e in possible)
                else:
                    event["state"] = "待确认"
        elif found := re.search(r"我(?:现在|最近|已经|以前)?(不再喜欢|不喜欢|最喜欢|喜欢|讨厌)([^，。！？!?\n]{1,24})",text):
            action, obj = found.groups()
            obj = obj.removesuffix("了").strip()
            event.update(kind="陈述",major="日常生活",minor="个人偏好",
                         key="" if "以前" in text else obj+"偏好",value=action,
                         labels={"关键词":[obj]} if obj else {})
        elif re.search(r"别再|不想听|不用给我|谢谢你|只想.*听|只想.*倾诉",text):
            event.update(kind="反馈",major="自身成长",minor="互动反馈",importance=.8)
        elif re.search("明天|下周|打算|计划|准备",text) and not re.search("辞职了|离职了",text):
            event.update(kind="计划",major="日常生活",minor="计划",state="等待")
        elif re.search("辞职|离职|工作|公司|同事",text):
            event.update(major="工作",minor="职场经历")
        elif re.search("难过|生气|开心|伤心",text):
            event.update(kind="情绪",major="日常生活",minor="心情",emotion=.8)
        out.append(event)
        batch.append(dict(event,id=row["id"],state=event.get("state","进行中")))
    return {"messages":result, "moves":[]}


class Reviewer:
    def __init__(self, store, client=None):
        self.store,self.client = store,client

    def plan(self, space, end):
        with self.store.connection() as db:
            rows = [dict(r) for r in db.execute("""SELECT r.id,r.content,r.ts,r.role
                FROM pending p JOIN raw r ON p.raw_id=r.id WHERE p.space=? AND p.raw_id<=?
                ORDER BY p.raw_id LIMIT ?""", (space,end,BATCH))]
            if not rows:
                return
            # 长消息单独处理，防止同一批累积过大。
            while len(rows)>1 and sum(len(r["content"]) for r in rows)>6000:
                rows.pop()
            context = [dict(r) for r in db.execute("""SELECT role,substr(content,1,400) AS text
                FROM raw WHERE space=? AND id<? ORDER BY id DESC LIMIT 4""",(space,rows[0]["id"]))][::-1]
            query = " ".join(r["content"][:90] for r in rows)
            previous = candidates(db,space,query,self.store.clock(),for_review=True)
            paths = [list(r) for r in db.execute("""SELECT DISTINCT major,minor FROM catalog
                WHERE space=? ORDER BY major,minor LIMIT 60""",(space,))]
        if self.client is None:
            answer = local_review(rows,previous)
        else:
            answer = ask(self.client,REVIEW,{
                "recent":context,"paths":paths,"existing":[dict(brief(e),key=e["fact_key"],
                 value=e["fact_value"],state=e["tree_state"]) for e in previous],
                "new":[dict(r,ts=display_time(r["ts"])) for r in rows]})
        return rows, answer, {e["id"] for e in previous}

    def commit(self, space, rows, result, allowed):
        messages, moves = result.get("messages"), result.get("moves",[])
        if not isinstance(messages,list) or not isinstance(moves,list):
            raise ValueError("模型整理格式有误")
        if (len(messages)!=len(rows) or
            any(not isinstance(m,dict) or type(m.get("raw_id")) is not int for m in messages) or
            {m["raw_id"] for m in messages}!={r["id"] for r in rows}):
            raise ValueError("模型遗漏或重复了原文编号")
        groups = {m["raw_id"]:m.get("events") for m in messages}
        now, added, current = self.store.clock(), [], {}
        with self.store.connection(True) as db:
            # 锁只覆盖写入，不覆盖模型耗时。并发整理时另一个进程可能已经处理了本批。
            pending = db.execute("SELECT raw_id FROM pending WHERE space=? ORDER BY raw_id LIMIT 1",
                                 (space,)).fetchone()
            if not pending or pending[0]!=rows[0]["id"]:
                return None
            for row in rows:
                items = groups[row["id"]]
                if not isinstance(items,list) or len(items)>3:
                    raise ValueError("每条消息必须给出零至三个事件")
                for e in items:
                    data = validate(row,e,allowed)
                    ref = e.get("parent_raw")
                    if ref is not None:
                        if type(ref) is not int or ref not in current or ref>=row["id"] or data["parent"]:
                            raise ValueError("批内父节点无效")
                        data["parent"] = current[ref]
                    eid = append_event(db,space,row,data,now)
                    current[row["id"]] = eid
                    added.append(eid)
                db.execute("INSERT INTO reviewed VALUES(?,?,?)",
                           (row["id"],now,"模型" if self.client else "本地规则"))
            for change in moves:
                if type(change.get("id")) is not int or change["id"] not in allowed:
                    raise ValueError("不允许调整候选范围外的分类")
                move(db,space,change["id"],change.get("major"),change.get("minor"),now)
        return added

    def run(self, space, batches=100):
        with self.store.connection() as db:
            end = db.execute("SELECT max(raw_id) FROM pending WHERE space=?",(space,)).fetchone()[0]
        total,events = 0,[]
        for _ in range(batches if end else 0):
            plan = self.plan(space,end)
            if plan is None:
                break
            result = self.commit(space,*plan)
            if result is not None:
                total += len(plan[0])
                events.extend(result)
        return {"processed":total,"created":len(events),"ids":events}

    def daily(self, hour=4):
        """服务运行时每天执行一次。失败的空间保留队列，其他空间继续。"""
        now = datetime.fromtimestamp(self.store.clock())
        if now.hour != hour:
            return {}
        day = now.date().isoformat()
        with self.store.connection() as db:
            spaces = [r[0] for r in db.execute("""SELECT DISTINCT p.space FROM pending p
                LEFT JOIN settings s ON s.name=p.space WHERE s.value IS NULL OR s.value<>?""",(day,))]
        results = {}
        for space in spaces:
            try:
                results[space] = self.run(space)
                with self.store.connection(True) as db:
                    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",(space,day))
            except Exception as exc:
                results[space] = {"error":type(exc).__name__}
        return results
