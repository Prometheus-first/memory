"""只调整动态层的目录与树结构。变更提案和新事件共用审核队列。"""
import hashlib
import json

from .storage import by_ids, clean, encode, move, reindex


def _branch(db,space,eid):
    return [tuple(r) for r in db.execute("""WITH RECURSIVE branch(id) AS (
        SELECT event_id FROM catalog WHERE space=? AND event_id=?
        UNION SELECT c.event_id FROM catalog c JOIN branch b ON c.parent=b.id WHERE c.space=?
    ) SELECT event_id,parent FROM catalog c JOIN branch b ON c.event_id=b.id
      WHERE c.space=? ORDER BY c.event_id""",(space,eid,space,space))]


def _snapshot(db,space,event,target):
    snap={"path":[event["major"],event["minor"]]}
    if "parent" in target:
        members=_branch(db,space,event["id"])
        snap.update(tree_id=event["tree_id"],parent=event["parent"],count=len(members),
                    branch=hashlib.sha256(encode(members).encode()).hexdigest())
        if target["parent"] is not None:
            parent=by_ids(db,space,[target["parent"]]).get(target["parent"])
            if not parent or (parent["raw_id"],parent["id"]) >= (event["raw_id"],event["id"]):
                raise ValueError("父事件必须在同一空间，并早于当前事件")
            if any(eid==parent["id"] for eid,_ in members):
                raise ValueError("不能把分支挂到自身或后代")
            snap["destination"]=parent["tree_id"]
    return snap


def proposal(db,space,change,allowed,targets):
    if not isinstance(change,dict) or set(change)-{"id","major","minor","parent","tree","reason"}:
        raise ValueError("只允许调整目录、父事件或拆分后的树名")
    eid=change.get("id")
    if type(eid) is not int or eid<=0 or eid not in targets:
        raise ValueError("不能调整本批未展示的正式事件")
    event=by_ids(db,space,[eid]).get(eid)
    if not event:
        raise ValueError("待调整的事件不存在")
    target={}
    if "major" in change or "minor" in change:
        major,minor=clean(change.get("major"),32),clean(change.get("minor"),32)
        if (major,minor)!=(event["major"],event["minor"]):
            target.update(major=major,minor=minor)
    action="调整分类"
    if "parent" in change:
        parent=change["parent"]
        if parent is not None and (type(parent) is not int or parent<=0 or parent not in allowed):
            raise ValueError("只能挂到本次展示过的正式事件")
        if parent!=event["parent"]:
            target["parent"]=parent
            if parent is None:
                action="拆分事件树"
                target["tree"]=clean(change.get("tree"),64)
            else:
                dest=by_ids(db,space,[parent]).get(parent)
                if not dest:
                    raise ValueError("找不到目标父事件")
                action="合并事件树" if event["parent"] is None else "移动分支"
                target.update(tree=dest["tree"],parent_summary=dest["summary"])
    if not target:
        return
    snap=_snapshot(db,space,event,target)
    return dict(kind=action,summary=event["summary"],quote=event["quote"],major=event["major"],
                minor=event["minor"],tree=event["tree"],parent=event["parent"],
                adjust=dict(id=eid,old=snap,target=target,
                            reason=clean(change.get("reason") or "",240,required=False)))


def stage_changes(db,space,changes,allowed,targets,now):
    if not isinstance(changes,list):
        raise ValueError("结构调整必须是列表")
    if not changes:
        return []
    pending={r[0] for r in db.execute("""SELECT json_extract(spec,'$.adjust.id') FROM drafts
                            WHERE space=? AND status='待确认' AND json_type(spec,'$.adjust')='object'""",(space,))}
    drafts=[]
    for change in changes:
        spec=proposal(db,space,change,allowed,targets)
        if spec is None:
            continue
        eid=spec["adjust"]["id"]
        if eid in pending:
            continue
        pending.add(eid)
        drafts.append(db.execute("""INSERT INTO drafts(space,raw_id,spec,created)
            SELECT space,raw_id,?,? FROM events WHERE space=? AND id=?""",
            (encode(spec),now,space,eid)).lastrowid)
    return drafts


def verify(db,space,adjust):
    event=by_ids(db,space,[adjust["id"]]).get(adjust["id"])
    if not event or _snapshot(db,space,event,adjust["target"])!=adjust["old"]:
        raise ValueError("待调整的分类或分支已经变化，请拒绝旧建议后重新整理")


def _refresh_tree(db,space,tree):
    latest=db.execute("""SELECT e.id,e.ts,d.spec FROM catalog c JOIN events e ON e.id=c.event_id
        LEFT JOIN drafts d ON d.event_id=e.id AND d.space=e.space AND d.status='已确认'
        WHERE c.space=? AND c.tree_id=? ORDER BY e.raw_id DESC,e.id DESC LIMIT 1""",
        (space,tree)).fetchone()
    if latest is None:
        # 只清理已空的派生目录。历史名称与原父节点在 tree_changes 中保留。
        db.execute("DELETE FROM trees WHERE space=? AND id=?",(space,tree))
        return
    state=json.loads(latest["spec"])["state"] if latest["spec"] else "待确认"
    db.execute("UPDATE trees SET latest=?,updated=?,state=? WHERE space=? AND id=?",
               (latest["id"],latest["ts"],state,space,tree))


def apply_change(db,space,adjust,now):
    eid,target=adjust["id"],adjust["target"]
    if "major" in target:
        move(db,space,eid,target["major"],target["minor"],now)
    if "parent" not in target:
        return
    event=by_ids(db,space,[eid])[eid]
    before,parent=event["tree_id"],target["parent"]
    members=_branch(db,space,eid)
    if parent is None:
        after=db.execute("""INSERT INTO trees(space,title,state,updated) VALUES(?,?,?,?)""",
                         (space,target["tree"],"待确认",now)).lastrowid
    else:
        after=by_ids(db,space,[parent])[parent]["tree_id"]
        if any(n==parent for n,_ in members):
            raise ValueError("调整会造成事件树循环")
    db.execute("UPDATE catalog SET parent=? WHERE event_id=? AND space=?",(parent,eid,space))
    title=db.execute("SELECT title FROM trees WHERE space=? AND id=?",(space,after)).fetchone()[0]
    if after!=before:
        db.executemany("UPDATE catalog SET tree_id=? WHERE space=? AND event_id=?",
                       ((after,space,n) for n,_ in members))
        for start in range(0,len(members),400):
            ids=[n for n,_ in members[start:start+400]]
            for item in by_ids(db,space,ids).values():
                reindex(db,item)
        _refresh_tree(db,space,before)
        _refresh_tree(db,space,after)
    db.executemany("""INSERT INTO tree_changes(space,event_id,branch,before_tree,after_tree,
        before_parent,after_parent,reason,ts) VALUES(?,?,?,?,?,?,?,?,?)""",
        ((space,n,eid,event["tree"],title,old,parent if n==eid else old,adjust["reason"],now)
         for n,old in members if n==eid or before!=after))
