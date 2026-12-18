"""持久层。原文和事件只追加，可更新的索引、分类、计数均为派生数据。"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def clean(value, maximum=128, *, required=True):
    if not isinstance(value, str) or "\x00" in value or len(value) > maximum:
        raise ValueError(f"需要不超过 {maximum} 字符的文本")
    if required and not value.strip():
        raise ValueError("内容不能为空")
    return value.strip()


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


@dataclass(frozen=True)
class Scope:
    """私聊传 account 和 user，群聊另传 room。三个值必须由宿主确定。"""
    account: str
    user: str
    room: str = ""

    def __post_init__(self):
        for index, value in enumerate((self.account, self.user, self.room)):
            clean(value, 256, required=index < 2)
            if value.strip() != value:
                raise ValueError("身份标识不能包含首尾空格")
        if not self.account or not self.user:
            raise ValueError("缺少账号或发言者")

    @property
    def key(self):
        return "s" + hashlib.sha256(encode([self.account, self.user, self.room]).encode()).hexdigest()


def tokens(text):
    """把中文按字与相邻双字切分，英文/数字按词切分。无第三方分词依赖。"""
    result = []
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9_]+|[^\W_]+", normalized(text)):
        if "\u3400" <= word[0] <= "\u9fff":
            result.extend(word[i:i+2] for i in range(len(word)-1))
            result.extend(word)
        else:
            result.append(word[:64])
    return list(dict.fromkeys(result))


SCHEMA = """
CREATE TABLE IF NOT EXISTS raw(
 id INTEGER PRIMARY KEY, space TEXT NOT NULL, role TEXT NOT NULL,
 content TEXT NOT NULL, ts REAL NOT NULL, external_id TEXT,
 UNIQUE(space,role,external_id)
);
CREATE INDEX IF NOT EXISTS raw_timeline ON raw(space,id);
CREATE TABLE IF NOT EXISTS reviewed(
 raw_id INTEGER PRIMARY KEY REFERENCES raw(id), ts REAL NOT NULL, method TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending(raw_id INTEGER PRIMARY KEY REFERENCES raw(id), space TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS pending_idx ON pending(space,raw_id);
CREATE TRIGGER IF NOT EXISTS queue_raw AFTER INSERT ON raw BEGIN
    INSERT INTO pending VALUES(NEW.id,NEW.space);
END;
CREATE TRIGGER IF NOT EXISTS finish_raw AFTER INSERT ON reviewed BEGIN
    DELETE FROM pending WHERE raw_id=NEW.raw_id;
END;
CREATE TABLE IF NOT EXISTS permanent(
 id INTEGER PRIMARY KEY, space TEXT NOT NULL, name TEXT NOT NULL,
 value TEXT NOT NULL, ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS permanent_idx ON permanent(space,name,id);
CREATE TABLE IF NOT EXISTS trees(
 id INTEGER PRIMARY KEY, space TEXT NOT NULL, title TEXT NOT NULL,
 state TEXT NOT NULL, latest INTEGER, updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS trees_idx ON trees(space,updated);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, space TEXT NOT NULL, raw_id INTEGER NOT NULL REFERENCES raw(id),
 kind TEXT NOT NULL, summary TEXT NOT NULL, quote TEXT NOT NULL,
 labels TEXT NOT NULL, fact_key TEXT NOT NULL, fact_value TEXT NOT NULL,
 confidence REAL NOT NULL, importance REAL NOT NULL, emotion REAL NOT NULL,
 impact REAL NOT NULL, ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS event_time ON events(space,ts);
CREATE INDEX IF NOT EXISTS event_raw ON events(raw_id);
CREATE INDEX IF NOT EXISTS event_fact ON events(space,fact_key,id);
CREATE TABLE IF NOT EXISTS catalog(
 event_id INTEGER PRIMARY KEY REFERENCES events(id), space TEXT NOT NULL,
 major TEXT NOT NULL, minor TEXT NOT NULL, tree_id INTEGER NOT NULL REFERENCES trees(id),
 parent INTEGER REFERENCES events(id), superseded INTEGER REFERENCES events(id),
 repetitions INTEGER NOT NULL, mentions INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS catalog_tree ON catalog(space,tree_id,event_id);
CREATE INDEX IF NOT EXISTS catalog_parent ON catalog(space,parent);
CREATE INDEX IF NOT EXISTS category_idx ON catalog(space,major,minor);
CREATE TABLE IF NOT EXISTS tree_changes(
 id INTEGER PRIMARY KEY, space TEXT NOT NULL, event_id INTEGER NOT NULL REFERENCES events(id),
 branch INTEGER NOT NULL REFERENCES events(id), before_tree TEXT NOT NULL, after_tree TEXT NOT NULL,
 before_parent INTEGER, after_parent INTEGER, reason TEXT NOT NULL, ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tree_changes_event ON tree_changes(space,event_id);
CREATE TABLE IF NOT EXISTS links(
 space TEXT NOT NULL, source INTEGER NOT NULL REFERENCES events(id),
 target INTEGER NOT NULL REFERENCES events(id), relation TEXT NOT NULL,
 PRIMARY KEY(space,source,target)
);
CREATE INDEX IF NOT EXISTS reverse_link ON links(space,target);
CREATE TABLE IF NOT EXISTS changes(
 id INTEGER PRIMARY KEY, space TEXT NOT NULL, event_id INTEGER NOT NULL,
 before_path TEXT NOT NULL, after_path TEXT NOT NULL, ts REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS lookup USING fts5(space, words, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chat_turns(
 id INTEGER PRIMARY KEY, space TEXT NOT NULL, nonce TEXT NOT NULL,
 question INTEGER NOT NULL REFERENCES raw(id), answer INTEGER NOT NULL REFERENCES raw(id),
 refs TEXT NOT NULL, UNIQUE(space,nonce)
);
CREATE INDEX IF NOT EXISTS turn_history ON chat_turns(space,id);
CREATE UNIQUE INDEX IF NOT EXISTS turn_question ON chat_turns(question);
CREATE UNIQUE INDEX IF NOT EXISTS turn_answer ON chat_turns(answer);
CREATE TABLE IF NOT EXISTS transcript(
 turn_id INTEGER PRIMARY KEY REFERENCES chat_turns(id), space TEXT NOT NULL,
 day TEXT NOT NULL, pos INTEGER NOT NULL, size INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS archive_days ON transcript(space,day,turn_id);
CREATE INDEX IF NOT EXISTS archive_progress ON transcript(space,turn_id);
CREATE TABLE IF NOT EXISTS dialogue_state(
 space TEXT PRIMARY KEY, through_id INTEGER NOT NULL, cycles INTEGER NOT NULL,
 summary TEXT NOT NULL, partial_id INTEGER NOT NULL DEFAULT 0, partial TEXT NOT NULL DEFAULT '',
 summary_id INTEGER
);
CREATE TABLE IF NOT EXISTS permanent_paths(
 rule_id INTEGER PRIMARY KEY REFERENCES permanent(id), major TEXT NOT NULL, minor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drafts(
 id INTEGER PRIMARY KEY, space TEXT NOT NULL, raw_id INTEGER NOT NULL REFERENCES raw(id),
 spec TEXT NOT NULL, status TEXT NOT NULL DEFAULT '待确认', event_id INTEGER REFERENCES events(id),
 created REAL NOT NULL, decided REAL
);
CREATE INDEX IF NOT EXISTS draft_queue ON drafts(space,status,id);
CREATE INDEX IF NOT EXISTS drafts_source ON drafts(raw_id);
CREATE TABLE IF NOT EXISTS schedule(
 space TEXT PRIMARY KEY, at TEXT NOT NULL, last_day TEXT, failure TEXT, retry_after REAL
);
"""

EVENT_SQL = """SELECT e.*,r.role, c.major,c.minor,c.tree_id,c.parent,c.superseded,
    c.repetitions,c.mentions,t.title AS tree,t.state AS tree_state
    FROM events e JOIN raw r ON r.id=e.raw_id AND r.space=e.space
    JOIN catalog c ON c.event_id=e.id AND c.space=e.space
    JOIN trees t ON t.id=c.tree_id AND t.space=e.space """


def event_dict(row):
    e = dict(row)
    e["labels"] = json.loads(e["labels"])
    return e


def rules(db, space):
    items = db.execute("""SELECT name,value FROM permanent
        WHERE space=? AND id IN (SELECT max(id) FROM permanent WHERE space=? GROUP BY name)
        ORDER BY id""", (space, space))
    return {row["name"]: row["value"] for row in items}


def rule_index(db, space):
    return [dict(r) for r in db.execute("""SELECT p.id,p.name,p.value,
        coalesce(c.major,'永固规则') AS major,coalesce(c.minor,'未分类') AS minor
        FROM permanent p LEFT JOIN permanent_paths c ON p.id=c.rule_id
        WHERE p.space=? AND p.id IN (SELECT max(id) FROM permanent WHERE space=? GROUP BY name)
        ORDER BY p.id""",(space,space))]


def by_ids(db, space, ids):
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = db.execute(EVENT_SQL + f"WHERE e.space=? AND e.id IN ({marks})", (space, *ids))
    return {r["id"]: event_dict(r) for r in rows}


def reindex(db, item):
    fields = [item["summary"], item["quote"], item["major"], item["minor"],
              item["fact_key"], item["fact_value"], item["tree"]]
    for values in item["labels"].values():
        fields.extend(values)
    words = " ".join(tokens(" ".join(fields)))
    db.execute("DELETE FROM lookup WHERE rowid=?", (item["id"],))
    db.execute("INSERT INTO lookup(rowid,space,words) VALUES (?,?,?)",
               (item["id"], item["space"], words))


def move(db, space, event_id, major, minor, now):
    row = by_ids(db, space, [event_id]).get(event_id)
    if not row:
        raise ValueError("找不到同一范围内的事件")
    old, new = [row["major"], row["minor"]], [clean(major, 32), clean(minor, 32)]
    if old == new:
        return
    db.execute("UPDATE catalog SET major=?,minor=? WHERE event_id=? AND space=?",
               (*new, event_id, space))
    db.execute("INSERT INTO changes(space,event_id,before_path,after_path,ts) VALUES(?,?,?,?,?)",
               (space, event_id, encode(old), encode(new), now))
    reindex(db, dict(row, major=new[0], minor=new[1]))


def append_event(db, space, raw, spec, now):
    """调用方负责验证来源及可见范围。先写不可变事件，再更新派生层。"""
    previous = None
    fact = spec["key"]
    if fact:
        previous = db.execute("""SELECT e.id,e.fact_value,c.repetitions,c.mentions FROM events e
            JOIN catalog c ON e.id=c.event_id WHERE e.space=? AND e.fact_key=?
            AND c.superseded IS NULL ORDER BY e.id DESC LIMIT 1""", (space, fact)).fetchone()
    rid = raw["id"]
    eid = db.execute("""INSERT INTO events(space,raw_id,kind,summary,quote,labels,fact_key,
            fact_value,confidence,importance,emotion,impact,ts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (space,rid,spec["kind"],spec["summary"],spec["quote"],encode(spec["labels"]),
             fact,spec["value"],spec["confidence"],spec["importance"],spec["emotion"],
             spec["impact"],raw["ts"])).lastrowid
    parent = spec["parent"]
    ref = by_ids(db, space, [parent]).get(parent) if parent else None
    if parent and not ref:
        raise ValueError("无效的父事件")
    if ref:
        tree_id = ref["tree_id"]
        db.execute("UPDATE trees SET latest=?,updated=?,state=? WHERE id=? AND space=?",
                   (eid,raw["ts"],spec["state"],tree_id,space))
    else:
        tree_id = db.execute("INSERT INTO trees(space,title,state,latest,updated) VALUES(?,?,?,?,?)",
                             (space,spec["tree"],spec["state"],eid,raw["ts"])).lastrowid
    repeat, mentions = 0, int(raw["role"] == "user")
    if previous:
        same = normalized(previous["fact_value"]) == normalized(spec["value"])
        if same:
            repeat = previous["repetitions"] + 1
            mentions += previous["mentions"]
        db.execute("UPDATE catalog SET superseded=? WHERE event_id=? AND space=?",
                   (eid, previous["id"], space))
        db.execute("INSERT INTO links VALUES(?,?,?,?)",
                   (space,eid,previous["id"],"印证" if same else "更新"))
    db.execute("INSERT INTO catalog VALUES(?,?,?,?,?,?,?,?,?)",
               (eid,space,spec["major"],spec["minor"],tree_id,parent,None,repeat,mentions))
    for other in spec["related"]:
        if other not in by_ids(db, space, [other]) or other >= eid:
            raise ValueError("无效的关联事件")
        db.execute("INSERT OR IGNORE INTO links VALUES(?,?,?,?)", (space,eid,other,"关联"))
    reindex(db, by_ids(db, space, [eid])[eid])
    return eid


class Store:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = Path(path).resolve(), clock
        self.archives = self.path.parent / "archives" / self.path.name
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection(init=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            # 旧版摘要覆盖到整个周期的末尾，NULL 表示沿用原来的 through_id。
            db.execute("BEGIN IMMEDIATE")
            if "summary_id" not in {row["name"] for row in db.execute("PRAGMA table_info(dialogue_state)")}:
                db.execute("ALTER TABLE dialogue_state ADD COLUMN summary_id INTEGER")
            for table in ("raw","events","permanent","changes","tree_changes","reviewed","chat_turns","transcript"):
                for op in ("UPDATE","DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS immutable_{table}_{op}
                        BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'immutable'); END""")

    @contextmanager
    def connection(self, write=False, *, init=False):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if not init:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            if db.in_transaction:
                db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def record(self, scope, role, content, external_id=None):
        if role not in ("user","assistant"):
            raise ValueError("只接受用户或机器人发言")
        clean(content, 32000)
        if external_id is not None:
            external_id = clean(external_id, 256)
        with self.connection(True) as db:
            if external_id:
                found = db.execute("SELECT id,content FROM raw WHERE space=? AND role=? AND external_id=?",
                                   (scope.key,role,external_id)).fetchone()
                if found:
                    if found["content"] != content:
                        raise ValueError("相同消息编号对应了不同内容")
                    return found["id"]
            return db.execute("INSERT INTO raw(space,role,content,ts,external_id) VALUES(?,?,?,?,?)",
                              (scope.key,role,content,self.clock(),external_id)).lastrowid

    def plant(self, scope, name, value):
        """管理端显式调用。保留同名规则的历次版本。"""
        name, value = normalized(clean(name, 64)), clean(value, 1200)
        with self.connection(True) as db:
            current = rules(db,scope.key)
            current[name] = value
            if len(encode(current)) > 5000:
                raise ValueError("永固规则总长超出当前模型预算，请先精简所选规则")
            db.execute("INSERT INTO permanent(space,name,value,ts) VALUES(?,?,?,?)",
                       (scope.key,name,value,self.clock()))

    def snapshot(self, scope, limit=50):
        """本机管理员视图。限制原文及事件展示条数。"""
        key = scope.key
        limit = min(200,max(1,int(limit)))
        with self.connection() as db:
            counts = {label:db.execute(f"SELECT count(*) FROM {table} WHERE space=?", (key,)).fetchone()[0]
                      for label,table in (("raw","raw"),("events","events"),("trees","trees"))}
            counts["pending"] = db.execute("SELECT count(*) FROM pending WHERE space=?", (key,)).fetchone()[0]
            events = [event_dict(r) for r in db.execute(EVENT_SQL +
                      "WHERE e.space=? ORDER BY e.id DESC LIMIT ?", (key,limit))]
            recent = [dict(r) for r in db.execute("""SELECT r.id,r.ts,r.role,r.content,p.method
                FROM raw r LEFT JOIN reviewed p ON p.raw_id=r.id WHERE r.space=?
                ORDER BY r.id DESC LIMIT ?""", (key,limit))]
            return dict(counts=counts, permanent=rules(db,key), events=events, raw=recent)

    def detail(self, scope, eid):
        key = scope.key
        with self.connection() as db:
            item = by_ids(db,key,[eid]).get(eid)
            if not item:
                raise ValueError("事件不存在")
            raw = db.execute("SELECT * FROM raw WHERE space=? AND id=?", (key,item["raw_id"])).fetchone()
            nodes = db.execute("""SELECT c.event_id AS id,c.parent,e.summary,e.ts FROM catalog c
                JOIN events e ON e.id=c.event_id WHERE c.space=? AND c.tree_id=?
                ORDER BY c.event_id""", (key,item["tree_id"]))
            links = db.execute("SELECT source,target,relation FROM links WHERE space=? AND (source=? OR target=?)",
                               (key,eid,eid))
            moves = db.execute("SELECT before_path,after_path,ts FROM changes WHERE space=? AND event_id=?",
                               (key,eid))
            branches = db.execute("""SELECT branch,before_tree,after_tree,before_parent,after_parent,
                reason,ts FROM tree_changes WHERE space=? AND event_id=? ORDER BY id""",(key,eid))
            return dict(item=item,raw=dict(raw),nodes=[dict(x) for x in nodes],branches=[dict(x) for x in branches],
                        links=[dict(x) for x in links],moves=[dict(x) for x in moves])
