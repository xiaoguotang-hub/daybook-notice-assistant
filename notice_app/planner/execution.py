"""Confirmed work, local estimates and isolated re-planning of an adopted task."""
import copy
import json
from collections import defaultdict
from datetime import timedelta
from math import ceil
from statistics import median
from types import SimpleNamespace
from uuid import uuid4

from .. import event_prep
from ..insights import plan_details
from . import adoption, service, snapshot
from .adoption import Conflict, digest
from .study import dt, midnight, MIN

SAMPLES = "planner_estimates_v1"


def active(plan):
    return [p for p in plan.get("segments", []) if not p.get("result")]


def state(plan):
    return plan.get("work") or {"total":sum(p["minutes"] for p in plan["segments"]),
                               "done":0, "spent":0}


def _latest(store, tid):
    row = store.conn.execute("SELECT kind,detail_json FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 1",
                             (tid,)).fetchone()
    return json.loads(row[1]) if row and row[0]=="user_plan" else {}


def review(store, now):
    now = adoption._clock(now)
    today = midnight(now)
    tomorrow = today+timedelta(days=1)
    cards, issues, upcoming, tracked = [], [], [], []
    with store._lock:
        review_tasks = store.list_tasks()
        try:
            snapshot.attach_prep_bounds(
                store, review_tasks, now=int(now.timestamp() // 60)
            )
        except Exception:
            pass
        for task in review_tasks:
            plan = task["plan"]
            if task["user_status"]!="open":
                continue
            tid = task["id"]
            title = task["title"]
            info = plan_details(task)
            if info["limit"]:
                tracked.append({"id":tid,"title":title,"limit":info["limit"],"status":snapshot._display_status(task)})
            if info["limit"] and tomorrow <= dt(info["limit"]) < tomorrow+timedelta(days=1):
                upcoming.append({"title":title, "at":info["limit"]})
            if not plan.get("segments"):
                continue
            work = state(plan)
            limit = info["limit"]
            old_limit = plan.get("original_limit")
            if old_limit and limit and dt(old_limit)!=dt(limit):
                issues.append(title + (" · 正式时间提前" if dt(limit)<dt(old_limit) else " · 正式时间延期") +
                              "，原计划 " + old_limit[5:16].replace("T"," ") + " → " + limit[5:16].replace("T"," "))
            if info["conflict"]:
                issues.append(title+" · 安排已超出正式时间，分段提醒暂停")
            if snapshot._display_status(task)!="must_do":
                issues.append(title+" · 状态已变，请回到通知核对")
                continue
            if task.get("snoozed_until") and dt(task["snoozed_until"])>now:
                continue
            parts = active(plan)
            missed = sum(1 for p in parts if dt(p["at"])+MIN*p["minutes"]<=now)
            if missed:
                issues.append(f"{title} · {missed} 段已过，等待核对")
            detail = _latest(store,tid)
            rule = plan.get("rule",{})
            cards.append(dict(id=tid,title=title,limit=limit,total=work["total"],done=work["done"],
                              restricted=bool(rule.get("resources") or rule.get("depends_on") or not rule),
                              spent=work["spent"],left=work["total"]-work["done"],parts=parts,
                              missed=missed, conflict=info["conflict"],
                              undo=bool(work.get("op")!="replan" and work.get("token") and detail.get("plan")==plan and not detail.get("undo")
                                        and work.get("limit")==limit)))
        logs = []
        reversed_steps = set()
        for tid,at,raw in store.conn.execute(
            "SELECT task_id,at,detail_json FROM task_events WHERE kind='user_plan' AND at>=? ORDER BY id DESC",
            ((today-timedelta(days=1)).isoformat(),)):
            entry = json.loads(raw)
            plan = entry.get("plan") or {}
            before = entry.get("before") or {}
            def token(p):
                return (p.get("work") or p.get("study") or {}).get("token")
            if entry.get("undo"):
                reversed_steps.add((tid,token(before)))
                continue
            if (tid,token(plan)) in reversed_steps:
                continue
            def credited(p):
                return p["work"]["spent"] if p.get("work") else p.get("study",{}).get("done",0)
            delta = credited(plan)-credited(before)
            if delta>0 and entry.get("adoption"):
                logs.append((dt(at).date(), delta))
        samples = read_samples(store)
    return dict(cards=cards, issues=issues, tracked=tracked, tomorrow=sorted(upcoming,key=lambda x:x["at"]),
                today=sum(n for d,n in logs if d==today.date()),
                yesterday=sum(n for d,n in logs if d<today.date()), samples=samples, samples_version=digest(samples), estimates=estimates(samples))


def read_samples(store):
    raw = store.get_meta(SAMPLES)
    return json.loads(raw) if raw else []


def estimates(samples):
    groups = defaultdict(list)
    for sample in samples:
        groups[(sample["kind"],sample["place"])].append(sample["minutes"])
    return [dict(kind=k,place=p,count=len(values),median=ceil(median(values)),
                 conservative=sorted(values)[ceil(.8*len(values))-1])
            for (k,p),values in groups.items() if len(values)>=5]


def sample_change(store, body):
    samples = read_samples(store)
    if body["operation"]=="forget":
        updated = [s for s in samples if s["id"]!=body.get("sample_id")]
        if len(updated)==len(samples):
            raise Conflict("样本已删除")
    else:
        kind,place,n=body.get("kind"),body.get("place"),body.get("minutes")
        if not all(isinstance(v,str) and 0<len(v.strip())<=40 for v in (kind,place)) or type(n)!=int or not 1<=n<=43200:
            raise ValueError("请输入类别、环境与实际耗时")
        item=dict(id=uuid4().hex,kind=kind.strip(),place=place.strip(),minutes=n)
        if body.get("samples_version")!=digest(samples):
            raise Conflict("样本已变化，请刷新")
        if len(samples)>=500:
            raise Conflict("已有 500 条样本，请先删除不再需要的记录")
        updated=[item,*samples]
    store.conn.execute("INSERT OR REPLACE INTO app_meta VALUES (?,?)",(SAMPLES,json.dumps(updated,ensure_ascii=False)))
    return {"ok":True}


def _repair(store, task, body, now):
    payload=copy.deepcopy(body.get("preview"))
    if (not isinstance(payload,dict) or payload.get("mode")!="real" or not payload.get("availability")
            or payload.get("days",7)!=7 or payload.get("input_revision")!=body["input_revision"]):
        raise ValueError("仅支持当前七天试算")
    tid=task["id"]
    plan=task["plan"]
    work=state(plan)
    left=work["total"]-work["done"]
    if left<=0:
        raise Conflict("工作量已完成")
    with store._lock:
        tasks=store.list_tasks()
        sources=store.list_sources()
        try:
            prep_links=event_prep.load_links(store)
        except Exception:
            prep_links={}
    try:
        snapshot.attach_prep_bounds(store, tasks, now=int(now.timestamp() // 60))
    except Exception:
        pass
    for t in tasks:
        if t["id"]==tid:
            t["plan"]={"minutes":left}
    # Only the selected task is released in the disposable solver view.
    view=SimpleNamespace(list_tasks=lambda:tasks,list_sources=lambda:sources,
                         prep_links=prep_links,repair_task=tid)
    payload.pop("input_revision")
    payload.update(stress=False,compare_candidates=True)
    rules=payload.setdefault("task_rules",{})
    if not isinstance(rules,dict) or not isinstance(rules.get(tid,{}),dict):
        raise ValueError()
    rule={**rules.get(tid,{}),**plan.get("rule",{}),"estimated_minutes":left}
    if body.get("short_tail") is True and rule.get("splittable"):
        rule["min_chunk_minutes"]=min(rule.get("min_chunk_minutes",15),left,15)
    if isinstance(payload.get("durations"),dict):
        payload["durations"].pop(tid,None)
    rules[tid]=rule
    locks=payload.get("locked_blocks",[])
    if not isinstance(locks,list) or not all(isinstance(b,dict) for b in locks):
        raise ValueError()
    payload["locked_blocks"]=[b for b in locks if b.get("task_id")!=tid]
    for part in active(plan):
        if part.get("locked"):
            start=dt(part["at"])
            if start<=now:
                raise Conflict("已锁定段已开始，请先记录或跳过该段")
            payload["locked_blocks"].append(dict(task_id=tid,start=part["at"],
                                                  end=(start+MIN*part["minutes"]).isoformat()))
    after=work.get("after")
    if after and dt(after)>now:
        # Constrain the selected task's release, leaving other tasks free to run.
        view.release=(tid,after)
    from .input import ValidationError
    try:
        res=service.preview_for_store(view,payload,now=now)
    except ValidationError as exc:
        raise Conflict(str(exc)[:160]) from exc
    other_gaps=list((res.get("coverage") or {}).get("other_gaps") or [])
    if not res["verification"]["ok"] or res["status"]!="feasible" or not res["data_complete"]:
        raise Conflict("现有时段或信息不足，请核对缺口、锁定段及截止时间，原计划保留")
    targets=adoption._targets(res["proposal"],{t["id"]:t for t in tasks},now)
    parts=targets.get(tid,[])
    if not parts or sum(p["minutes"] for p in parts)!=left:
        raise Conflict("剩余工作无法完整排入七天，请检查截止时间")
    for t in tasks:
        other=t["plan"]
        if (t["user_status"]=="open" and tid in other.get("rule",{}).get("depends_on",[])
                and active(other) and dt(parts[-1]["at"])+parts[-1]["minutes"]*MIN>dt(active(other)[0]["at"])):
            raise Conflict("新时段与已采用的后续任务冲突，请先调整后续计划")
    return dict(ok=True,parts=parts,fingerprint=digest([body["preview"],tid,parts]),
                other_gaps=other_gaps)


def change(ctx,body):
    store=ctx.store
    op=body.get("operation")
    now=adoption._clock(ctx.planner_now)
    if body.get("confirm") is not True and op!="preview":
        raise ValueError()
    if op in ("sample","forget"):
        with store._write_scope():
            return sample_change(store,body)
    tid=body.get("task_id")
    if not isinstance(tid,str) or not isinstance(body.get("input_revision"),str):
        raise ValueError()
    def current():
        t=store.get_task(tid)
        if (not t or t["user_status"]!="open" or not t["plan"].get("segments")
                or snapshot._display_status(t)!="must_do" or ctx.runtime.snapshot().get("syncing")
                or (t.get("snoozed_until") and dt(t["snoozed_until"])>now)
                or adoption._revision(store,now)!=body["input_revision"]):
            raise Conflict("任务已变化或同步中，请重新核对")
        return t
    if op in ("preview","replan"):
        result=_repair(store,current(),body,now)
        if op=="preview":
            return result
        if body.get("fingerprint")!=result["fingerprint"]:
            raise Conflict("方案已变化，请重新试算")
    with store._write_scope():
        now=adoption._clock(ctx.planner_now)
        task=current()
        try:
            snapshot.attach_prep_bounds(store, [task], now=int(now.timestamp() // 60))
        except Exception:
            pass
        old=task["plan"]
        plan=copy.deepcopy(old)
        work=dict(state(old))
        key=uuid4().hex
        limit=plan_details(task)["limit"]
        if op=="undo":
            detail=_latest(store,tid)
            if not work.get("token") or detail.get("plan")!=old or detail.get("undo") or work["limit"]!=limit:
                raise Conflict("任务已变化，无法撤销")
            plan=detail["before"]
            if not plan.get("segments"):
                raise Conflict("请通过采用记录撤销")
            if work.get("op")=="replan":
                raise Conflict("重新排程后请使用新的试算调整时间")
        else:
            if op=="replan":
                if dt(result["parts"][0]["at"])<=now:
                    raise Conflict("首段已经开始，请重试")
                plan.update(segments=result["parts"],original_limit=limit,
                            at=result["parts"][0]["at"],minutes=result["parts"][0]["minutes"])
                work.pop("after",None)
            elif op in ("complete","partial","skip","delay"):
                part=next((p for p in active(plan) if p["at"]==body.get("at")),None)
                if not part:
                    raise Conflict("该工作段已经处理")
                n=body.get("minutes",0)
                if type(n)!=int or not 0<=n<=43200 or (op in ("complete","partial") and not n):
                    raise ValueError()
                if op=="partial" and n>=part["minutes"]:
                    raise ValueError("部分完成时间须小于本段预计时间")
                if op=="delay":
                    if part.get("locked"):
                        raise Conflict("锁定段不能延后，可明确跳过后再试排")
                    delay=body.get("delay")
                    if type(delay)!=int or not 1<=delay<=10080:
                        raise ValueError()
                    after=max(now,dt(part["at"]))+MIN*delay
                    work["after"]=max(after,dt(work.get("after",after.isoformat()))).isoformat()
                if op in ("complete","partial"):
                    work["done"]+=part["minutes"] if op=="complete" else n
                    work["spent"]+=n
                part["result"]=op
                part["actual"]=n if op in ("complete","partial") else 0
            else:
                raise ValueError()
            work.update(token=key,limit=limit,op=op)
            plan["work"]=work
        adoption._plan_tx(store,tid,old,plan,now.isoformat(timespec="seconds"),key,op=="undo")
        return dict(ok=True)
