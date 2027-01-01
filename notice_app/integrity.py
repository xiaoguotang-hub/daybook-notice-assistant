"""Validate business records on startup and on disposable restore copies."""
import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from uuid import uuid4
from . import briefing

ERRORS = (TypeError,ValueError,KeyError,AttributeError,IndexError,OverflowError)


def check_time(value):
    if value is not None and not datetime.fromisoformat(value).tzinfo:
        raise ValueError("时间缺少时区")


def metadata(key, raw):
    if key=="local_box":
        box=json.loads(raw)
        if not isinstance(box,list):
            raise ValueError()
        for entry in box:
            if not all(k in entry for k in ("id","items","at","title","body","seen","ok")):
                raise ValueError()
            for tid,dt in entry["items"]:
                check_time(dt)
        return
    if key=="local_cases":
        cases=json.loads(raw)
        if not isinstance(cases,dict) or not all(isinstance(c.get("text"),str) and c.get("tag") for c in cases.values()):
            raise ValueError()
        return
    if key=="planner_estimates_v1":
        samples=json.loads(raw)
        if not isinstance(samples,list) or len(samples)>500:
            raise ValueError()
        for item in samples:
            if not all(isinstance(item[k],str) and 0<len(item[k])<=40 for k in ("id","kind","place")) or type(item["minutes"])!=int or not 1<=item["minutes"]<=43200:
                raise ValueError()
        return
    prefix=key.partition(":")[0]
    if prefix not in {"visual_anchor","visual_coverage","capture","analysis","plan","briefing",
                      "visual_anchor_context","visual_read_checkpoint","planner_action"}:
        return
    obj=json.loads(raw)
    if prefix=="visual_anchor":
        if not isinstance(obj,list) or not all(isinstance(t,str) for t in obj):
            raise ValueError()
        return
    if not isinstance(obj,dict):
        raise ValueError()
    if prefix=="planner_action":
        if (obj["id"] != key.partition(":")[2] or not isinstance(obj["signature"], str)
                or not isinstance(obj["items"], dict) or not obj["items"] or not obj["at"]):
            raise ValueError()
        check_time(obj["at"])
        check_time(obj.get("undone"))
        for tid, entry in obj["items"].items():
            if (not tid or not isinstance(entry["title"], str) or type(entry["event"]) != int
                    or not isinstance(entry["before"], dict) or entry["before"].get("at")
                    or not entry["after"]["segments"] or entry["after"]["adoption"] != obj["id"]
                    or "deadline" not in entry or "event_start" not in entry):
                raise ValueError()
            for plan in (entry["before"], entry["after"]):
                metadata("plan:" + tid, json.dumps(plan))
    if prefix=="plan":
        check_time(obj.get("at"))
        if "study" in obj:
            s = obj["study"]
            if (not obj.get("at") or type(obj.get("minutes"))!=int or "segments" in obj
                    or not isinstance(s.get("token"),str) or not s["token"] or not s["limit"]):
                raise ValueError()
            check_time(s["limit"])
            for state in (s,s.get("previous")):
                if state is None:
                    continue
                if (type(state["done"])!=int or not 0 <= state["done"] <= obj["minutes"]
                        or type(state["scheduled"])!=bool or not isinstance(state["parts"],list)
                        or (not state["scheduled"] and state["parts"])):
                    raise ValueError()
                total = state["done"]
                end = 0
                for part in state["parts"]:
                    check_time(part["at"])
                    start = datetime.fromisoformat(part["at"]).timestamp()
                    if start < end or type(part["minutes"])!=int or not 1 <= part["minutes"] <= 75:
                        raise ValueError()
                    total += part["minutes"]
                    end = start + 60*part["minutes"]
                if total>obj["minutes"]:
                    raise ValueError()
        if "work" in obj:
            w=obj["work"]
            if (not obj.get("segments") or not w["token"] or any(type(w[k])!=int for k in ("total","done","spent"))
                    or not 0<=w["done"]<=w["total"] or w["spent"]<0
                    or w["op"] not in ("partial","complete","delay","skip","replan")):
                raise ValueError()
            check_time(w.get("after"))
            check_time(w.get("limit"))
        if "segments" in obj:
            if not isinstance(obj["segments"],list) or not obj["segments"] or not obj.get("adoption"):
                raise ValueError()
            for part in obj["segments"]:
                if not isinstance(part,dict) or not part.get("at") or type(part.get("minutes"))!=int or not 0 < part["minutes"] <= 43200:
                    raise ValueError()
                check_time(part["at"])
                if part.get("result") not in (None,"partial","complete","delay","skip"):
                    raise ValueError()
                if not isinstance(part.get("location", ""), str):
                    raise ValueError()
            if not isinstance(obj["adoption"], str) or any(
                datetime.fromisoformat(a["at"]).timestamp() + a["minutes"]*60 > datetime.fromisoformat(b["at"]).timestamp()
                for a,b in zip(obj["segments"], obj["segments"][1:])
            ):
                raise ValueError()
            if any(obj.get(k)!=obj["segments"][0][k] for k in ("at","minutes")):
                raise ValueError()
        if obj.get("minutes") is not None and type(obj["minutes"])!=int:
            raise ValueError()
    if prefix=="briefing":
        if not isinstance(obj.get("seen",{}),dict) or not isinstance(obj.get("entries",{}),dict):
            raise ValueError()
        if any(not isinstance(v,dict) for v in obj.get("entries",{}).values()):
            raise ValueError()
        if "running" in obj:
            briefing._complete(obj,obj["running"]["started_at"],True)
        if obj.get("last") is not None and not isinstance(obj["last"],dict):
            raise ValueError()
    if prefix=="visual_coverage":
        if not all(isinstance(obj.get(k,[]),list) for k in ("clues","acknowledged","missing_ids")):
            raise ValueError()
        if any(not isinstance(c,dict) or not c.get("id") for c in obj.get("clues",[])):
            raise ValueError()
        for k in ("missing","failures"):
            if type(obj.get(k,0))!=int:
                raise ValueError()
    if prefix=="analysis":
        if not obj["signature"] or not isinstance(obj["run"]["tasks"],list):
            raise ValueError()
    if prefix=="capture":
        if not isinstance(obj["loaded"]["envelopes"],list) or not obj["group"]:
            raise ValueError()
        float(obj["until"])


def inspect(db, repair=False):
    db.row_factory=sqlite3.Row
    def isolate(key,raw):
        if not repair:
            raise ValueError("备份包含异常数据，请选择其他快照")
        db.execute("INSERT INTO app_meta VALUES (?,?)",("quarantine:"+uuid4().hex+":"+key,raw))
    for key,raw in db.execute("SELECT key,value FROM app_meta WHERE key NOT LIKE 'quarantine:%'").fetchall():
        try:
            metadata(key,raw)
        except ERRORS:
            isolate(key,raw)
            db.execute("DELETE FROM app_meta WHERE key=?",(key,))
            if key.startswith(("visual_anchor:","capture:","visual_coverage:")):
                sid=key.split(":")[1]
                db.execute("UPDATE source_state SET status='error',error_message='数据异常已隔离，请补读' WHERE source_id=?",(sid,))
                if key.startswith("capture:"):
                    db.execute("UPDATE app_meta SET key=? WHERE key=?",("quarantine:"+uuid4().hex+":anchor","visual_anchor:"+sid))
    fields={"steps_json":[],"evidence_json":[],"review_flags_json":[],"uncertainties_json":[],
            "deadline_json":None,"event_start_json":None,"recurrence_json":None}
    for row in db.execute("SELECT * FROM tasks").fetchall():
        fixes={}
        for k,default in fields.items():
            try:
                value=json.loads(row[k]) if row[k] is not None else None
                if default is not None:
                    if not isinstance(value,list) or not all(isinstance(x,dict if k=="evidence_json" else str) for x in value):
                        raise ValueError()
                    if k=="evidence_json" and any("message_id" not in e for e in value):
                        raise ValueError()
                elif value is not None:
                    if not isinstance(value,dict):
                        raise ValueError()
                    check_time(value.get("at"))
            except ERRORS:
                fixes[k]=None if default is None else "[]"
                if k in ("deadline_json","event_start_json"):
                    fixes["deadline_at" if k=="deadline_json" else "event_at"]=None
        if fixes:
            isolate("task:"+row["id"],json.dumps(dict(row),ensure_ascii=False))
            fixes.update(ai_status="needs_review",review_confirmed=0,review_flags_json='["damaged_record"]')
            db.execute("UPDATE tasks SET "+",".join(k+"=?" for k in fixes)+" WHERE id=?",(*fixes.values(),row["id"]))
    for row in db.execute("SELECT * FROM task_events WHERE kind GLOB 'notice_*'").fetchall():
        try:
            if not json.loads(row["detail_json"])["source"]["message_id"]:
                raise ValueError()
        except ERRORS:
            isolate("event:"+str(row["id"]),json.dumps(dict(row),ensure_ascii=False))
            db.execute("UPDATE task_events SET kind='isolated', detail_json='{}' WHERE id=?",(row["id"],))
    for row in db.execute("SELECT * FROM sources"):
        if not row["conversation_id"] or not row["source"]:
            raise ValueError("群配置不完整")


def trial(db):
    from .store import Store
    from .server import build_state,AppContext
    from .runtime import RuntimeState
    from notice_parser.config import Settings
    with closing(sqlite3.connect(":memory:")) as copy:
        db.backup(copy)
        inspect(copy)
        store=Store.__new__(Store)
        store._lock=threading.RLock()
        store.path=":memory:"
        store.conn=copy
        briefing.recover(store)
        state=build_state(AppContext(store,RuntimeState(),Settings(api_key=None)),include_history=False)
        # All rows were checked by inspect(). The dashboard intentionally omits
        # dismissed and cleared records, but they still belong in the backup.
        expected = {row[0] for row in copy.execute("""
            SELECT t.id FROM tasks t
            LEFT JOIN cleared_tasks c ON c.task_id=t.id
            WHERE t.user_status <> 'dismissed' AND c.cleared_at IS NULL
        """)}
        visible = [task["id"] for task in state["tasks"]]
        if len(visible) != len(expected) or set(visible) != expected:
            raise ValueError("备份恢复后的可见任务与原记录不一致")
        json.dumps(state,allow_nan=False)
