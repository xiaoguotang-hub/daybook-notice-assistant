"""Aggregate local counts only. No chat contents or contact names in metrics."""
import json
import re
import logging
from collections import defaultdict
from datetime import datetime
from .store import SHANGHAI


def count(store, **values):
    try:
        with store._write_scope():
            key="counters:"+datetime.now(SHANGHAI).strftime("%Y-%m")
            data=json.loads(store.get_meta(key) or "{}")
            for k,n in values.items():
                data[k]=data.get(k,0)+n
            store.conn.execute("INSERT OR REPLACE INTO app_meta VALUES (?,?)",(key,json.dumps(data)))
    except Exception as exc:
        logging.warning("counter_error type=%s",type(exc).__name__)


def stats(store):
    with store._lock:
        rows=store.conn.execute("SELECT key,value FROM app_meta WHERE key GLOB 'counters:*' ORDER BY key DESC LIMIT 12")
        result={}
        for key,value in rows:
            try:
                obj=json.loads(value)
                if isinstance(obj,dict):
                    result[key[9:]]=obj
            except ValueError:
                continue
        pending=store.conn.execute("SELECT count(*) FROM messages WHERE analysis_status='pending'").fetchone()[0]
        manual=store.conn.execute("""SELECT count(*) FROM task_events WHERE kind='user_deadline'
            OR (kind='user_edit' AND detail_json LIKE '%"deadline"%')""").fetchone()[0]
        risks=store.conn.execute("SELECT count(*) FROM tasks WHERE review_flags_json LIKE '%local_risk%'").fetchone()[0]
        return dict(months=result,pending=pending,manual_dates=manual,risks=risks)


def associate(tasks):
    # A strong shared quote after removing dates/clocks can reveal a conflicting deadline.
    groups=defaultdict(list)
    for t in tasks:
        if t["user_status"]!="open":
            continue
        for e in t["evidence"]:
            if not e.get("verified") or e.get("platform") not in ("qq","wechat"):
                continue
            text=re.sub(r"(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]?|\d{1,2}[:：点]\d{0,2}分?|今天|明天|后天|[本下]?周[一二三四五六日天]","",e.get("quote",""))
            text=re.sub(r"[\W_]","",text)
            if len(text)>=12:
                groups[text].append((t,e))
    for entries in groups.values():
        if len(entries)<2:
            continue
        # Index one source per group rather than comparing every task pair.
        unique={(e.get("platform"),e.get("conversation_id")):(t,e) for t,e in entries}
        if len(unique)<2:
            continue
        for task,ev in entries:
            for origin,(other,e) in list(unique.items())[:12]:
                if origin==(ev.get("platform"),ev.get("conversation_id")) or task["id"]==other["id"]:
                    continue
                times=[(key,(task.get(key) or {}).get("at"),(other.get(key) or {}).get("at")) for key in ("deadline","event_start")]
                note=dict(name=e.get("conversation_name") or "另一群",id=other["id"],
                          conflict=any(a and b and a!=b for _,a,b in times),
                          at=next((b for _,a,b in times if a and b and a!=b),None))
                if note not in task.setdefault("related",[]):
                    task["related"].append(note)
    return sum(bool(t.get("related")) for t in tasks)
