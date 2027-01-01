"""Private, local-only review and delivery records."""
import json
import hashlib
from datetime import datetime
from uuid import uuid4
from .store import now_iso, SHANGHAI
from .safety import requirements

TAGS=("与我无关","重复任务","时间错误","漏掉通知","需要转发","重要通知")


def read(store,key,default):
    try:
        data=json.loads(store.get_meta(key) or "null")
        return data if isinstance(data,type(default)) else default
    except ValueError:
        return default


def write(store,key,obj):
    store.conn.execute("INSERT OR REPLACE INTO app_meta VALUES (?,?)",(key,json.dumps(obj,ensure_ascii=False)))


def push(store,title,body,ok,items):
    with store._write_scope():
        box=read(store,"local_box",[])
        entry=dict(id=uuid4().hex,title=title,body=body,at=now_iso(),ok=ok,items=items,seen=False)
        write(store,"local_box",[entry]+box[:199])


def inbox(store,tasks,now):
    states={t["id"]:("dismissed" if t.get("cleared_at") else t["user_status"]) for t in tasks}
    hidden={
        t["id"] for t in tasks
        if t.get("series_hidden") is True
        or t.get("series_state") in {"paused","ended","past_end","past_event"}
    }
    box=read(store,"local_box",[])
    titles = {t["id"]: t.get("title", "") for t in tasks}
    visible = []
    for row in box:
        items = [item for item in row["items"] if states.get(item[0]) != "dismissed"]
        if len(items) != len(row["items"]):
            if not items:
                continue
            # A saved digest is free text. Rebuild the visible part from the
            # remaining IDs instead of guessing which line contained the title.
            body = "\n".join(dict.fromkeys(titles.get(tid, "") for tid, _ in items))
            row = dict(row, items=items, title="事项提醒", body=body)
        visible.append(row)
        # Occurrences hidden by a paused/ended series or a passed end/exam cap
        # are no longer pending: keep their old reminders out of the unread
        # count, but come back once the series is resumed/restored.
        done=items and all(states.get(tid) in ("done","dismissed") or tid in hidden for tid,_ in items)
        expired=any(dt and datetime.fromisoformat(dt)<now and states.get(tid)=="open" and tid not in hidden for tid,dt in items)
        row["status"]="已处理" if done else "已查看" if row["seen"] else "已过期未查看" if expired else "未查看"
    return visible


def feedback(store,payload):
    tag=payload.get("tag")
    if tag not in TAGS:
        raise ValueError("请选择反馈类型")
    task=store.get_task(payload.get("id")) if isinstance(payload.get("id"),str) else None
    sample=str(payload.get("text") or "").strip()[:1500]
    if task:
        sample="\n".join(e["quote"] for e in task["evidence"] if e.get("verified"))[:1500] or task["action"]
    if not sample:
        raise ValueError("请提供对应原文")
    key=hashlib.sha256((tag+sample).encode()).hexdigest()
    with store._write_scope():
        cases=read(store,"local_cases",{})
        cases[key]=dict(tag=tag,text=sample,at=now_iso(),title=task["title"] if task else "")
        write(store,"local_cases",cases)


def replay(store):
    cases=read(store,"local_cases",{})
    rows=[]
    for key,item in cases.items():
        hit=bool(list(requirements(item["text"])))
        expected={"漏掉通知":True,"重要通知":True,"与我无关":False}.get(item["tag"])
        status="人工复核" if expected is None else "符合预期" if hit==expected else "需复核"
        rows.append(dict(id=key,**item,hit=hit,result=status))
    return rows[::-1]


def ledger(store,sid,ids,tasks,start):
    if not ids:
        return
    mapped={}
    for task in tasks:
        for e in task.get("evidence",[]):
            if e.get("verified"):
                mapped[e["message_id"]]="待核对" if task.get("status")=="needs_review" else "已关联事项"
    for row in store.conn.execute("SELECT detail_json FROM task_events WHERE id>? AND kind GLOB 'notice_*'",(start,)):
        mid=json.loads(row[0]).get("source",{}).get("message_id")
        mapped[mid]="变更记录"
    for row in store.conn.execute("SELECT evidence_json FROM tasks WHERE id LIKE 'extra_%' AND user_status='open'"):
        for ev in json.loads(row[0]):
            mapped[ev["message_id"]]="补交待核对"
    history=read(store,"flow:"+str(sid),[])
    counts={}
    for mid in ids:
        result=mapped.get(mid,"未提取事项")
        counts[result]=counts.get(result,0)+1
        write(store,"outcome:"+mid,result)
    write(store,"flow:"+str(sid),[dict(at=now_iso(),counts=counts,total=len(ids))]+history[:29])


def report(store,query):
    with store._lock:
        groups=[]
        for s in store.list_sources():
            sid=str(s["id"])
            groups.append(dict(name=s["conversation_name"],window=read(store,"window:"+sid,{}),history=read(store,"flow:"+sid,[])))
        text=query.get("q",[""])[0][:100]
        page=max(0,min(100000,int(query.get("page",["0"])[0])))
        rows=store.conn.execute("""SELECT s.conversation_name,m.ts_iso,m.content,m.analysis_status,a.value
            FROM messages m JOIN sources s ON s.id=m.source_id
            LEFT JOIN app_meta a ON a.key='outcome:'||m.id
            WHERE instr(m.content,?) OR instr(s.conversation_name,?)
            ORDER BY m.ts DESC,m.rowid DESC LIMIT 51 OFFSET ?""",(text,text,page*50)).fetchall()
        records=[dict(name=r[0],at=r[1],text=r[2],result="待处理" if r[3]=="pending" else json.loads(r[4]) if r[4] else "早期记录") for r in rows[:50]]
        return dict(ok=True,groups=groups,records=records,more=len(rows)>50,cases=replay(store))
