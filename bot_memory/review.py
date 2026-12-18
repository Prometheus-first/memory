"""增量整理。模型只输出建议，权限、可见 id、来源和事务边界由程序约束。"""
from __future__ import annotations

import json
import threading
import math
import re
from datetime import datetime

from .models import REVIEW, REORGANIZE, ask
from .lifecycle import archive, archived_rows
from .retrieval import PAGE, checked, display_time
from .storage import EVENT_SQL, append_event, clean, normalized, rule_index, event_dict, encode
from .review_index import context as review_context, history_index, details
from .structure import apply_change, stage_changes, verify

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
    if not isinstance(event.get("labels") or {},dict):
        raise ValueError("索引标签必须是对象")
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
                    event["parent"] = max(possible,key=lambda e:e["raw_id"])["id"]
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


RULE_PATHS = """你只整理永固层的两级目录。根据每条现行规则的含义归类，允许复用、新建或调整路径。
不修改、增删或总结任何规则。返回 {"paths":[{"id":1,"major":"行为规范","minor":"隐私"}]}。
每个输入 id 必须出现一次，目录名称分别限32字。"""


def set_time(store, space, at):
    if not isinstance(at,str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",at):
        raise ValueError("请输入 00:00 到 23:59 的时间")
    with store.connection(True) as db:
        db.execute("""INSERT INTO schedule(space,at) VALUES(?,?)
            ON CONFLICT(space) DO UPDATE SET at=excluded.at,failure=NULL,retry_after=NULL""",(space,at))


def draft_list(db,space,offset=0,limit=30):
    rows=db.execute("""SELECT d.*,r.role,r.ts FROM drafts d JOIN raw r ON r.id=d.raw_id
        WHERE d.space=? AND d.status='待确认' ORDER BY d.id LIMIT ? OFFSET ?""",(space,limit,offset))
    return [dict(dict(r),spec=json.loads(r["spec"])) for r in rows]


def decide(store, space, ids, accept):
    """调用方只能提交看过的候选编号，不能替换候选内容。批准及其旧值变更在同一事务提交。"""
    if (type(accept) is not bool or not isinstance(ids,list) or not ids
        or any(type(i) is not int or i<=0 for i in ids) or len(set(ids))!=len(ids)):
        raise ValueError("请明确选择待确认的记忆和操作")
    now = store.clock()
    added,adjusted = [],[]
    with store.connection(True) as db:
        def resolve(ref):
            if not ref or ref>0:
                return ref
            row = db.execute("SELECT status,event_id FROM drafts WHERE space=? AND id=?",
                             (space,-ref)).fetchone()
            if not row or row["status"]=="待确认":
                raise ValueError(f"请先处理关联的候选 #{-ref}，也可以一起确认")
            # 被拒的父节点不入库，子事件独立建树。
            return row["event_id"]
        # 整批核对用户看到的原结构，再执行调整。先调整历史分支，再接入新事件。
        selected=[]
        for did in sorted(ids):
            row = db.execute("""SELECT r.*,d.spec FROM drafts d JOIN raw r ON r.id=d.raw_id
                AND r.space=d.space WHERE d.space=? AND d.id=? AND d.status='待确认'""",(space,did)).fetchone()
            if not row:
                raise ValueError("候选已处理或不存在，请刷新后重试")
            spec=json.loads(row["spec"])
            if accept and "adjust" in spec:
                verify(db,space,spec["adjust"])
            selected.append((did,row,spec))
        for did,row,spec in sorted(selected,key=lambda entry:"adjust" not in entry[2]):
            eid = None
            if accept and "adjust" in spec:
                apply_change(db,space,spec["adjust"],now)
                adjusted.append(spec["adjust"]["id"])
            elif accept:
                if spec["key"] and db.execute("""SELECT 1 FROM drafts WHERE space=? AND status='待确认'
                        AND id<? AND json_extract(spec,'$.key')=? LIMIT 1""",(space,did,spec["key"])).fetchone():
                    raise ValueError("请先处理同一事项更早的候选，也可以一起确认")
                spec["parent"]=resolve(spec["parent"])
                spec["related"]=[link for ref in spec["related"] if (link:=resolve(ref))]
                eid=append_event(db,space,row,spec,now)
                added.append(eid)
            db.execute("UPDATE drafts SET status=?,event_id=?,decided=? WHERE id=?",
                       ("已确认" if accept else "已拒绝",eid,now,did))
    return {"processed":len(ids),"created":len(added),"ids":added,"adjusted":len(adjusted)}


def local_history(db,space):
    """离线演示只用争执类事件判断后续。按类别查询全部历史，不按时间截断。"""
    events = [event_dict(r) for r in db.execute(EVENT_SQL+
              "WHERE e.space=? AND c.minor='争执与和解'",(space,))]
    pending = [dict(dict(r),spec=json.loads(r["spec"])) for r in db.execute(
        """SELECT id,spec,raw_id FROM drafts WHERE space=? AND status='待确认'
        AND json_extract(spec,'$.minor')='争执与和解' AND json_type(spec,'$.adjust') IS NULL ORDER BY id""",
        (space,))]
    roots={e["id"]:e["tree_id"] for e in events}
    for d in pending:
        e=d["spec"]
        roots[-d["id"]]=roots.get(e["parent"],e["parent"] or -d["id"])
        events.append(dict(e,id=-d["id"],raw_id=d["raw_id"],tree_id=roots[-d["id"]],
                           tree_state=e["state"],fact_key=e["key"],fact_value=e["value"]))
    return sorted(events,key=lambda e:e["raw_id"],reverse=True)


class Reviewer:
    def __init__(self, store, client=None):
        self.store,self.client = store,client
        self._guard = threading.Lock()
        self._busy = set()
        self._progress = {}

    def busy(self,space):
        with self._guard:
            return space in self._busy

    def progress(self,space):
        with self._guard:
            return self._progress.get(space)

    def organize_rules(self,space):
        with self.store.connection() as db:
            rows=rule_index(db,space)
        if not rows or not self.client:
            return
        answer=ask(self.client,RULE_PATHS,{"rules":rows}).get("paths")
        allowed={r["id"] for r in rows}
        if not isinstance(answer,list) or len(answer)!=len(rows):
            raise ValueError("永固层目录缺少规则编号")
        with self.store.connection(True) as db:
            for path in answer:
                if (not isinstance(path,dict) or type(path.get("id")) is not int
                        or path["id"] not in allowed or set(path)!={"id","major","minor"}):
                    raise ValueError("永固层只允许调整已有规则的目录")
                allowed.remove(path["id"])
                db.execute("INSERT OR REPLACE INTO permanent_paths VALUES(?,?,?)",
                           (path["id"],clean(path["major"],32),clean(path["minor"],32)))

    def plan(self, space, end, correction=""):
        with self.store.connection() as db:
            rows = [dict(r) for r in db.execute("""SELECT r.id,r.content,r.ts,r.role
                FROM pending p JOIN raw r ON p.raw_id=r.id WHERE p.space=? AND p.raw_id<=?
                ORDER BY p.raw_id LIMIT ?""", (space,end,BATCH))]
            if not rows:
                return
            while len(rows)>1 and sum(len(r["content"]) for r in rows)>6000:
                rows.pop()
            archived_rows(self.store,db,space,rows)
            context = [dict(r) for r in db.execute("""SELECT role,substr(content,1,400) AS text
                FROM raw WHERE space=? AND id<? ORDER BY id DESC LIMIT 4""",(space,rows[0]["id"]))][::-1]
            if self.client is None:
                previous=local_history(db,space) if any(CONFLICT.search(r["content"]) for r in rows) else []
            else:
                index=history_index(db,space)
        if self.client is None:
            answer = local_review(rows,previous)
        else:
            task=dict(recent=context,new=[dict(r,ts=display_time(r["ts"])) for r in rows])
            paths,previous=review_context(self.store,self.client,space,task,index)
            answer=ask(self.client,REVIEW,dict(task,paths=paths,existing=previous,correction=correction))
        return rows, answer, {e["id"] for e in previous}

    def stage(self, space, rows, result, allowed):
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
            pending = db.execute("SELECT raw_id FROM pending WHERE space=? ORDER BY raw_id LIMIT 1",
                                 (space,)).fetchone()
            if not pending or pending[0]!=rows[0]["id"]:
                return None
            added.extend(stage_changes(db,space,moves,allowed,allowed,now))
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
                    did=db.execute("INSERT INTO drafts(space,raw_id,spec,created) VALUES(?,?,?,?)",
                                   (space,row["id"],encode(data),now)).lastrowid
                    current[row["id"]] = -did
                    added.append(did)
                db.execute("INSERT INTO reviewed VALUES(?,?,?)",
                           (row["id"],now,"模型" if self.client else "本地规则"))
        return added

    def _reorganize(self,space):
        """手动回顾全库。逐页检查已确认事件，不重复提取原话或修改永固层。"""
        if not self.client:
            raise ValueError("回顾旧记忆需要模型版工作台")
        with self.store.connection() as db:
            index=history_index(db,space,include_drafts=False)
        ids=[e["id"] for group in index.values() for e in group]
        paths=list(index)
        large=len(ids)>PAGE//150 or len(encode(paths))>PAGE
        if len(encode(paths))>PAGE:
            paths=[]
        proposed=[]
        for start in range(0,len(ids),24):
            with self._guard:
                self._progress[space]={"done":start,"total":len(ids)}
            batch=ids[start:start+24]
            with self.store.connection() as db:
                targets=details(db,space,batch)
                parents={r["parent"] for r in targets if r["parent"]} - set(batch)
                existing=details(db,space,sorted(parents))
            task={"targets":targets}
            # 大库先核对当前页与直接前序，按需跨页，避免每 24 条都重复通读整个分类。
            if large:
                payload=dict(task,paths=paths,existing=existing,can_lookup=True)
            else:
                selected,existing=review_context(self.store,self.client,space,task,index,batch)
                payload=dict(task,paths=selected,existing=existing)
            for attempt in range(2):
                try:
                    result=ask(self.client,REORGANIZE,payload)
                    if payload.get("can_lookup") and result.get("lookup"):
                        lookup=checked(result,set(batch),"lookup")
                        needs={"targets":[r for r in targets if r["id"] in lookup]}
                        selected,extra=review_context(self.store,self.client,space,needs,index,batch)
                        existing=list({r["id"]:r for r in existing+extra}.values())
                        payload=dict(task,paths=selected,existing=existing,checked_ids=lookup)
                        result=ask(self.client,REORGANIZE,payload)
                    allowed=set(batch).union(e["id"] for e in existing)
                    with self.store.connection(True) as db:
                        added=stage_changes(db,space,result.get("moves"),allowed,set(batch),self.store.clock())
                    proposed.extend(added)
                    break
                except ValueError as exc:
                    if attempt:
                        raise
                    payload["correction"]=str(exc)
        return {"processed":len(ids),"proposed":len(proposed),"draft_ids":proposed}

    def run(self, space, batches=None, *, reorganize=False):
        with self._guard:
            if space in self._busy:
                raise RuntimeError("本空间正在整理，请勿重复提交")
            self._busy.add(space)
        try:
            if reorganize:
                return self._reorganize(space)
            with self.store.connection() as db:
                end = db.execute("SELECT max(raw_id) FROM pending WHERE space=?",(space,)).fetchone()[0]
            archived=archive(self.store,space)
            total,drafts = 0,[]
            while end and (batches is None or batches>0):
                plan=self.plan(space,end)
                if plan is None:
                    break
                try:
                    result=self.stage(space,*plan)
                except ValueError as exc:
                    if not self.client:
                        raise
                    # 仅重试校验失败的批次，不跳过任何消息。
                    retry=self.plan(space,end,str(exc))
                    if retry is None:
                        break
                    plan=retry
                    result=self.stage(space,*retry)
                if result is not None:
                    total+=len(plan[0])
                    drafts.extend(result)
                if batches is not None:
                    batches-=1
            self.organize_rules(space)
            with self.store.connection(True) as db:
                db.execute("UPDATE schedule SET failure=NULL,retry_after=NULL WHERE space=? AND failure IS NOT NULL",
                           (space,))
            return {"processed":total,"proposed":len(drafts),"draft_ids":drafts,"archived":archived}
        finally:
            with self._guard:
                self._busy.remove(space)
                self._progress.pop(space,None)

    def daily(self, hour=4, since=None):
        """服务只在跨过设定时刻后执行，首次启动不提前处理私人历史记录。"""
        if hour is None:
            return {}
        now = datetime.fromtimestamp(self.store.clock())
        day = now.date().isoformat()
        with self.store.connection() as db:
            spaces = [dict(r) for r in db.execute("""SELECT x.space,s.* FROM
                (SELECT space FROM pending UNION SELECT space FROM permanent UNION SELECT space FROM schedule) x
                LEFT JOIN schedule s ON s.space=x.space""")]
        results = {}
        for row in spaces:
            space=row["space"]
            at=row["at"] if row["at"] is not None else f"{hour:02d}:00"
            if (not at or now.strftime("%H:%M") < at or row["last_day"]==day
                or (row["retry_after"] or 0)>now.timestamp() or self.busy(space)):
                continue
            due=datetime.fromisoformat(day+"T"+at)
            if since is not None and not row["failure"] and due.timestamp()<=since:
                continue
            try:
                results[space] = self.run(space)
                with self.store.connection(True) as db:
                    db.execute("""INSERT INTO schedule(space,at,last_day) VALUES(?,?,?)
                        ON CONFLICT(space) DO UPDATE SET last_day=excluded.last_day,
                        failure=NULL,retry_after=NULL""",(space,at,day))
            except Exception as exc:
                results[space] = {"error":type(exc).__name__}
                with self.store.connection(True) as db:
                    db.execute("""INSERT INTO schedule(space,at,failure,retry_after) VALUES(?,?,?,?)
                        ON CONFLICT(space) DO UPDATE SET failure=excluded.failure,retry_after=excluded.retry_after""",
                        (space,at,type(exc).__name__,self.store.clock()+600))
        return results
