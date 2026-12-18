"""仅监听本机的记忆工作台。用 python -B app.py 启动。"""
import argparse
import json
import secrets
import threading
import webbrowser
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bot_memory import Memory, Scope, configured_client
from bot_memory.chat import Chat
from bot_memory.lifecycle import progress
from bot_memory.review import draft_list, set_time
from bot_memory.storage import EVENT_SQL, clean, encode, event_dict, rules

ROOT = Path(__file__).resolve().parent
DEMO = "示例空间"
DEFAULT = "我的空间"


class Console:
    def __init__(self, memory, hour=4, demo=True):
        self.memory, self.hour = memory,hour
        self.chat = Chat(memory)
        self.demo = demo and memory.client is None
        with memory.connection(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS workspaces(name TEXT PRIMARY KEY)")
            db.execute("INSERT OR IGNORE INTO workspaces VALUES(?)",(DEFAULT,))
            if self.demo:
                db.execute("INSERT OR IGNORE INTO workspaces VALUES(?)",(DEMO,))
        if self.demo:
            self.seed()

    def seed(self):
        sc = Scope("console",DEMO)
        if self.memory.snapshot(sc)["counts"]["raw"]:
            return
        self.memory.plant(sc,"隐私","私人谈话只在当前空间使用。")
        for index, text in enumerate([
            "我喜欢弹琴","我下周打算去杭州，顺便见几位老朋友。",
            "你好","我今天辞职了，准备先休息一段时间。",
            "我现在不喜欢弹琴了","要是我有一千万就好了。",
            "我和女朋友小红因为买手机的事情吵架了。",
            "小明来劝和。","后来我和小红谈了谈，终于和好了。"]):
            self.memory.record(sc,"user",text,str(index))
        demo=self.memory.review(sc)
        if demo["draft_ids"]:
            self.memory.decide(sc,demo["draft_ids"],accept=True)

    def state(self,scope,request):
        with self.memory.connection() as db:
            space=scope.key
            spaces=[row[0] for row in db.execute("SELECT name FROM workspaces ORDER BY rowid")]
            stats={table:db.execute(f"SELECT count(*) FROM {table} WHERE space=?",(space,)).fetchone()[0]
                   for table in ("events","raw","pending","trees")}
            fixed=rules(db,space)
            stats["drafts"]=db.execute("SELECT count(*) FROM drafts WHERE space=? AND status='待确认'",
                                       (space,)).fetchone()[0]
            plan=db.execute("SELECT * FROM schedule WHERE space=?",(space,)).fetchone()
            at=plan["at"] if plan else f"{self.hour or 0:02d}:00"
            cycle=progress(db,space)
            stats["permanent"]=len(fixed)
            cats=[dict(r) for r in db.execute("""SELECT major,minor,count(*) AS n FROM catalog
                WHERE space=? GROUP BY major,minor ORDER BY n DESC,major,minor""",(space,))]
            view=request.get("view","events")
            if view=="chat":
                sql="SELECT id FROM raw WHERE space=? AND 0"
                params=[space]
            elif view=="raw":
                sql="""SELECT r.id,r.role,r.content,r.ts,p.method,
                    (SELECT count(*) FROM drafts WHERE raw_id=r.id AND status='待确认') AS proposed,
                    (SELECT count(*) FROM events
                    WHERE raw_id=r.id) AS extracted FROM raw r LEFT JOIN reviewed p
                    ON p.raw_id=r.id WHERE r.space=? ORDER BY r.id DESC"""
                params=[space]
            elif view=="permanent":
                sql="""SELECT id,name,value,ts,major,minor, id=(SELECT max(id) FROM permanent p2
                    WHERE p2.space=p.space AND p2.name=p.name) AS active
                    FROM permanent p LEFT JOIN permanent_paths c ON p.id=c.rule_id
                    WHERE space=? ORDER BY id DESC"""
                params=[space]
            else:
                sql=EVENT_SQL+" WHERE e.space=?"
                params=[space]
                if request.get("path"):
                    major,minor=request["path"]
                    sql+=" AND c.major=? AND c.minor=?"
                    params.extend([clean(major,32),clean(minor,32)])
                sql+=" ORDER BY e.id DESC"
            offset=max(0,min(10**8,int(request.get("offset",0))))
            if view=="drafts":
                entries=draft_list(db,space,offset,31)
            else:
                data=db.execute(sql+" LIMIT 31 OFFSET ?",(*params,offset))
                entries=[dict(r) if view in ("raw","permanent") else event_dict(r) for r in data]
            return dict(spaces=spaces,stats=stats,categories=cats,fixed=fixed,items=entries[:30],
                        more=len(entries)>30,mode=getattr(self.memory.client,"model",None),
                        hour=self.hour,demo=self.demo,cycle=cycle,at=at,canReorganize=bool(self.memory.client),
                        archiveDir=str(self.memory.archives / space),
                        busy=self.memory.reviewer.busy(space),failure=plan["failure"] if plan else None)

    def execute(self,request,emit=None):
        if not isinstance(request,dict):
            raise ValueError("请求格式无效")
        name=clean(request.get("space",DEFAULT),48)
        sc=Scope("console",name)
        action=request.get("action")
        m=self.memory
        if action=="create":
            with m.connection(True) as db:
                if not db.execute("INSERT OR IGNORE INTO workspaces VALUES(?)",(name,)).rowcount:
                    raise ValueError("已存在同名空间")
            return {"ok":True}
        with m.connection() as db:
            if not db.execute("SELECT 1 FROM workspaces WHERE name=?",(name,)).fetchone():
                raise ValueError("找不到该空间")
        if action=="state":
            return self.state(sc,request)
        if action=="progress":
            with m.connection() as db:
                return dict(cycle=progress(db,sc.key),busy=m.reviewer.busy(sc.key),organizing=m.reviewer.progress(sc.key),
                    pending=db.execute("SELECT count(*) FROM pending WHERE space=?",(sc.key,)).fetchone()[0],
                    drafts=db.execute("SELECT count(*) FROM drafts WHERE space=? AND status='待确认'",
                                      (sc.key,)).fetchone()[0])
        if action=="chat_history":
            return self.chat.history(sc,request.get("before",0))
        if action=="chat":
            return self.chat.reply(sc,request,emit or (lambda *args: None))
        if action=="detail":
            return m.detail(sc,int(request["id"]))
        if action=="record":
            return {"raw":m.record(sc,request.get("role","user"),request["text"],request.get("nonce"))}
        if action=="plant":
            m.plant(sc,request["key"],request["value"])
            return {"ok":True}
        if action=="review":
            return m.review(sc)
        if action=="reorganize":
            return m.reorganize(sc)
        if action=="decide":
            return m.decide(sc,request["ids"],accept=request["accept"])
        if action=="schedule":
            if self.hour is None:
                raise ValueError("启动参数已关闭自动整理")
            set_time(m,sc.key,request["at"])
            return {"ok":True}
        if action=="search":
            return m.recall(sc,request["text"],request.get("force") is True)
        raise ValueError("不支持的操作")


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self,status,payload,mime="application/json"):
        content=(encode(payload) if mime=="application/json" else payload).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Content-Length",str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def local(self):
        return self.headers.get("Host")==self.server.authority

    def do_GET(self):
        if not self.local():
            return self.send(403,{})
        if self.path=="/ready":
            return self.send(200,{"app":"memory-console","model":getattr(self.server.console.memory.client,"model",None)})
        files={"/":("index.html","text/html"),"/style.css":("style.css","text/css"),
               "/app.js":("app.js","text/javascript")}
        if self.path not in files:
            return self.send(404,{})
        filename,mime=files[self.path]
        content=(ROOT/"web"/filename).read_text("utf-8")
        self.send(200,content.replace("__TOKEN__",self.server.token),mime)

    def dialogue(self,request):
        self.send_response(200)
        self.send_header("Content-Type","application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Connection","close")
        self.end_headers()
        self.close_connection=True
        def emit(kind,data):
            self.wfile.write((encode({"type":kind,"data":data})+"\n").encode())
            self.wfile.flush()
        try:
            turn=self.server.console.execute(request,emit)
            emit("done",turn)
        except (ValueError,RuntimeError) as exc:
            emit("error",str(exc)[:180])
        except Exception as exc:
            print("对话失败",type(exc).__name__,flush=True)
            emit("error","对话暂时无法完成，请重试。")

    def do_POST(self):
        if (self.path!="/api" or not self.local() or
                self.headers.get("Origin") not in (None,"http://"+self.server.authority) or
                self.headers.get("X-Memory-Token")!=self.server.token):
            return self.send(403,{"error":"访问已失效，请刷新本地页面。"})
        try:
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=256000:
                raise ValueError("请求大小无效")
            request=json.loads(self.rfile.read(length))
            if isinstance(request,dict) and request.get("action")=="chat":
                try:
                    self.dialogue(request)
                except (BrokenPipeError,ConnectionError):
                    pass
                return
            result=self.server.console.execute(request)
        except (ValueError,RuntimeError) as exc:
            return self.send(400,{"error":str(exc)[:180]})
        except (KeyError,TypeError,AttributeError,OverflowError):
            return self.send(400,{"error":"字段格式无效，当前批次未写入。"})
        except Exception as exc:
            print("操作失败",type(exc).__name__)
            return self.send(500,{"error":"操作未完成，请检查数据库状态及模型配置。"})
        self.send(200,result)


def make_server(console,port=0):
    server=ThreadingHTTPServer(("127.0.0.1",port),Handler)
    server.authority=f"127.0.0.1:{server.server_port}"
    server.token=secrets.token_urlsafe(32)
    server.console=console
    return server


def schedule(console,stop):
    since=console.memory.clock()
    since=since-since%60-1
    while not stop.is_set():
        try:
            now=console.memory.clock()
            report=console.memory.reviewer.daily(console.hour,since)
            since=now
            if report:
                print("定时整理空间数",len(report),"失败数",sum("error" in item for item in report.values()))
        except Exception as exc:
            print("定时整理异常",type(exc).__name__)
        stop.wait(20)


def main():
    arg=argparse.ArgumentParser()
    arg.add_argument("--port",type=int,default=8876)
    arg.add_argument("--open",action="store_true")
    arg.add_argument("--hour",type=int,choices=range(24),default=4)
    arg.add_argument("--no-schedule",action="store_true")
    arg.add_argument("--no-demo",action="store_true")
    arg.add_argument("--db",type=Path)
    args=arg.parse_args()
    client=configured_client()
    path=args.db or ROOT/"data"/("model.sqlite3" if client else "local.sqlite3")
    console=Console(Memory(path,client),None if args.no_schedule else args.hour,not args.no_demo)
    stop=threading.Event()
    try:
        instance=make_server(console,args.port)
    except OSError:
        # 双击同一个启动文件时，重新打开已有的工作台。
        if not args.open:
            raise
        probe=HTTPConnection("127.0.0.1", args.port, timeout=2)
        try:
            probe.request("GET","/ready")
            info=json.loads(probe.getresponse().read(4096))
            if info=={"app":"memory-console","model":getattr(client,"model",None)}:
                webbrowser.open(f"http://127.0.0.1:{args.port}/")
                return
        except (OSError,HTTPException,ValueError):
            pass
        finally:
            probe.close()
        raise
    with instance as server:
        url="http://"+server.authority+"/"
        print("记忆系统",url,"模型 "+client.model if client else "离线规则模式",flush=True)
        if args.open:
            webbrowser.open(url)
        if not args.no_schedule:
            threading.Thread(target=schedule,args=(console,stop),daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__=="__main__":
    main()
