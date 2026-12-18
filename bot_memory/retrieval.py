"""只读候选检索、有限关联扩展及交回主 Agent 的证据包。"""
import math
import re
from datetime import datetime

from .storage import by_ids, encode, normalized, rules, tokens

MAX_PACKET = 1500
MAX_CANDIDATES = 18
SYNONYMS = [
    ("吵架","争吵","争执","吵起来","矛盾","闹别扭","拌嘴","冲突","和好","劝和","和解"),
    ("女朋友","女友","对象","恋人"), ("辞职","离职","辞了职","裸辞"),
    ("工作","公司","上班","同事"), ("吃饭","午饭","晚饭","饮食","午餐","早餐"),
    ("计划","打算","准备"), ("喜欢","偏好","爱好"), ("约定","承诺","答应"),
]
HISTORY = re.compile(r"之前|以前|过去|当时|那时候|去年|上个月|变化|曾经|原来|上次")
STOP = set("的了在我你和她他与有啊吗呢是又也把就都这一下很还不呀现在什么怎么记得谁为什么会")


def display_time(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="minutes")


def terms(query):
    q = normalized(query)
    t = [a for a in tokens(q) if not (len(a) == 1 and a in STOP)]
    expanded = [s for group in SYNONYMS if any(s in q for s in group) for s in group]
    base = [a for a in t if len(a) > 1 and not all(x in STOP for x in a)]
    combined = base[:28] + [a for a in tokens(" ".join(expanded)) if len(a)>1]
    # 有完整检索词时，不让“第”“集”等单字淹没专名和编号。
    if not combined:
        combined += [a for a in t if len(a)==1][:8]
    else:
        combined += [a for a in t if a in {"猫", "狗", "琴", "钱", "茶", "车"}]
    return list(dict.fromkeys(combined))[:48], set(base)


def candidates(db, space, query, now, *, history=False, for_review=False):
    """先在带范围条件的 FTS 索引命中，再按树和显式关系扩一跳。"""
    search, exact = terms(query)
    active = rules(db,space)
    history = history or bool(HISTORY.search(query))
    ids = []
    if search:
        expression = "space:" + space + " AND words:(" + " OR ".join(
            '"'+t+'"' for t in search) + ")"
        ids = [r[0] for r in db.execute("""SELECT rowid FROM lookup
            WHERE lookup MATCH ? ORDER BY rank LIMIT 72""", (expression,))]
    recent = [r[0] for r in db.execute(
        "SELECT id FROM events WHERE space=? ORDER BY id DESC LIMIT 10", (space,))]
    pool = by_ids(db,space,list(dict.fromkeys(ids + recent)))
    def visible(e):
        return for_review or ((history or not e["superseded"]) and
                (not e["fact_key"] or e["fact_key"] not in active))
    def score(e, linked=False):
        values = [v for entries in e["labels"].values() for v in entries]
        text = " ".join([e["summary"], e["quote"],e["tree"], e["major"],
                          e["minor"], e["fact_key"], e["fact_value"],*values])
        present = set(tokens(text))
        hits = present.intersection(search)
        matches = len(exact.intersection(present))
        semantic = min(1, (matches + .36 * len(hits - exact))/max(1,min(4,len(exact))))
        entity = float(any(normalized(v) in normalized(query) for v in values if v))
        days = max(0,(now-e["ts"])/86400)
        long_term = (.35*e["importance"] + .20*e["emotion"] + .25*e["impact"]
                     + .1*min(e["repetitions"]/5,1) + .1*min(e["mentions"]/5,1))
        long_term *= .5 + .5*math.exp(-days/(20+180*long_term))
        time_match = math.exp(-days/30)
        for word, offset in (("今天",0),("昨天",1),("前天",2)):
            if word in query:
                delta = datetime.fromtimestamp(now).date()-datetime.fromtimestamp(e["ts"]).date()
                time_match = float(delta.days==offset)
                break
        value = .40*semantic + .25*linked + .15*entity + .10*long_term + .10*time_match
        return dict(e, score=round(value,4), matched=sorted(hits)[:8], linked=bool(linked))
    ranked = sorted((score(e) for e in pool.values() if visible(e)),
                    key=lambda e:(e["score"],e["id"]),reverse=True)
    roots = [r for r in ranked if r["matched"]][:4]
    related = set()
    for root in roots:
        eid = root["id"]
        if root["parent"]:
            related.add(root["parent"])
        related.update(r[0] for r in db.execute(
            "SELECT event_id FROM catalog WHERE space=? AND tree_id=? ORDER BY event_id DESC LIMIT 4",
            (space,root["tree_id"])))
        related.update(r[0] for r in db.execute("""SELECT CASE WHEN source=? THEN target ELSE source END
            FROM links WHERE space=? AND (source=? OR target=?) LIMIT 5""", (eid,space,eid,eid)))
    extra = by_ids(db,space,list(related - pool.keys()))
    pool.update(extra)
    root_ids = {r["id"] for r in roots}
    final = [score(r, r["id"] in related and r["id"] not in root_ids)
             for r in pool.values() if visible(r)]
    final.sort(key=lambda e:(e["id"] in root_ids,e["score"],e["id"]),reverse=True)
    return final[:MAX_CANDIDATES]


def brief(event):
    return dict(id=event["id"], role=event["role"], time=display_time(event["ts"]), kind=event["kind"],
                summary=event["summary"], confidence=event["confidence"],
                tree=event["tree"], path=[event["major"],event["minor"]],
                parent=event["parent"], historical=bool(event["superseded"]),
                labels=event["labels"], match=event["matched"])


def packet(selected, uncertain):
    """交给主模型的是可追溯摘录，禁止子模型编写不受约束的自由文本。"""
    data = {"uncertain":bool(uncertain) or not selected, "evidence":[]}
    for e in selected[:5]:
        row = {"id":e["id"], "role":e["role"], "time":display_time(e["ts"]), "kind":e["kind"],
               "quote":e["quote"][:220], "confidence":e["confidence"],
               "historical":bool(e["superseded"])}
        if e["kind"] in ("推断","经验"):
            row["interpretation"] = e["summary"][:100]
        data["evidence"].append(row)
        if len(encode(data)) > MAX_PACKET:
            data["evidence"].pop()
    if not data["evidence"]:
        data["uncertain"] = True
    return data


class SearchAgent:
    def __init__(self, store, client=None):
        self.store, self.client = store, client

    def search(self, scope, query, question=None):
        from .models import ask, SEARCH
        query = query[:400]
        question = (question or query)[:600]
        history = bool(HISTORY.search(question))
        pool = {}
        trace = []
        selected, uncertain = [], True
        for turn in range(2):
            with self.store.connection() as db:
                found = candidates(db,scope.key,query,self.store.clock(),history=history)
            pool.update({e["id"]:e for e in found})
            trace.append({"query":query,"candidates":len(found)})
            if not pool:
                break
            if self.client is None:
                selected = [e for e in found if e["matched"] or e["linked"]][:4]
                uncertain = True
                break
            response = ask(self.client, SEARCH,
                {"question":question,"query":query,"can_follow_up":turn==0,
                 "candidates":[dict(brief(e),quote=e["quote"][:220]) for e in pool.values()]})
            ids = response.get("ids")
            if not isinstance(ids,list) or any(type(i) is not int or i not in pool for i in ids):
                raise ValueError("子 Agent 返回了候选范围外的编号")
            selected = [pool[i] for i in dict.fromkeys(ids)][:5]
            uncertain = response.get("uncertain") is not False
            more = response.get("follow_up")
            if turn or not isinstance(more,str) or not more.strip() or more.strip()==query:
                break
            query = more.strip()[:400]
        # 模型调用期间管理者可能刚刚修改了永固规则，交回前重新检查。
        with self.store.connection() as db:
            active = rules(db,scope.key)
            latest = by_ids(db,scope.key,[e["id"] for e in selected])
            selected = [latest[e["id"]] for e in selected if e["id"] in latest]
            selected = [e for e in selected if e["fact_key"] not in active
                        and (history or not e["superseded"])]
        return {"packet":packet(selected,uncertain), "rounds":trace}
