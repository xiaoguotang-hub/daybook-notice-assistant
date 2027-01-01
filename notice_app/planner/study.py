"""Rolling preparation for dated events. Time passing never counts as progress."""
import json
from datetime import datetime, timedelta
from math import ceil
from uuid import uuid4

from .. import event_prep
from ..store import SHANGHAI
from . import adoption, service, snapshot
from .adoption import Conflict, digest

DAY = timedelta(days=1)
MIN = timedelta(minutes=1)


def dt(value):
    parsed = datetime.fromisoformat(value)
    return parsed.astimezone(SHANGHAI) if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI)


def midnight(value):
    return value.replace(hour=0, minute=0, second=0, microsecond=0)


def _prep_estimate(task, link):
    plan = task.get("plan") or {}
    minutes = plan.get("minutes")
    if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes > 0:
        return minutes
    template = event_prep.TEMPLATES.get(str((link or {}).get("template_id") or ""))
    if template and template.get("estimated_minutes"):
        return int(template["estimated_minutes"])
    return 0


def _source_key(task):
    rule = task.get("recurrence") or {}
    series = rule.get("series_id") if isinstance(rule, dict) else None
    if isinstance(series, str) and series:
        return "series:" + series
    return "task:" + str(task.get("id"))


def _occurrence_order(task):
    rule = task.get("recurrence") or {}
    anchor = rule.get("anchor_date") if isinstance(rule, dict) else None
    if isinstance(anchor, str) and anchor:
        return (anchor, str(task.get("id")))
    return (str(task.get("completed_at") or "")[:10] or "9999", str(task.get("id")))


def _latest_done_event(store, task_id):
    """Event id of the latest completion (0 when it predates audit events)."""
    try:
        with store._lock:
            row = store.conn.execute(
                "SELECT MAX(id) FROM task_events WHERE task_id=? AND kind='user_done'",
                (task_id,),
            ).fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def _credit_view(tasks, link, saved, total, manual_done, store):
    """Return (credited_total, sources) for one event's linked preparation.

    Credits are derived from the actual task states (done / recorded partial
    minutes), so repeating a read cannot deduct the same work twice.  A link
    without an explicit user choice (all legacy records) contributes zero:
    existing records are never merged silently.
    """
    by_id = {str(task.get("id")): task for task in tasks}
    raw_credits = saved.get("credits") if isinstance(saved.get("credits"), dict) else {}
    decisions = link.get("study_credit") if isinstance(link.get("study_credit"), dict) else {}
    groups = {}
    order = []
    for task_id in event_prep.link_task_ids(link):
        task = by_id.get(task_id)
        if task is None:
            continue
        key = _source_key(task)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(task)
    remaining = max(0, total - max(0, manual_done))
    credited = 0
    sources = []
    for key in order:
        members = sorted(groups[key], key=_occurrence_order)
        decision = decisions.get(key) if isinstance(decisions.get(key), dict) else {}
        mode = decision.get("mode") if decision.get("mode") in ("counted", "separate") else None
        baseline = decision.get("baseline") if isinstance(decision.get("baseline"), dict) else {}
        occurrences = []
        source_credited = 0
        for task in members:
            task_id = str(task.get("id"))
            estimate = _prep_estimate(task, link)
            status = task.get("user_status")
            partial = raw_credits.get(task_id, 0)
            if type(partial) is not int or isinstance(partial, bool):
                partial = 0
            partial = max(0, min(partial, max(0, estimate - 1)))
            raw = 0
            if mode == "counted":
                if status == "done":
                    # Tasks already done when the user opted in are baseline,
                    # not retroactive progress.  A reopen + complete creates a
                    # newer user_done event, so it counts even in the same second.
                    excluded = False
                    if task_id in baseline:
                        recorded = baseline.get(task_id)
                        if isinstance(recorded, int):
                            excluded = _latest_done_event(store, task_id) <= recorded
                        else:
                            excluded = recorded == task.get("completed_at")
                    if not excluded:
                        raw = estimate
                elif status == "open":
                    raw = partial
            applied = max(0, min(raw, remaining - credited))
            credited += applied
            source_credited += applied
            occurrences.append({
                "id": task_id,
                "title": "已完成的准备" if task.get("cleared_at") else str(task.get("title") or ""),
                "anchor": str((task.get("recurrence") or {}).get("anchor_date") or ""),
                "user_status": status,
                "completed_at": task.get("completed_at"),
                "estimate_minutes": estimate,
                "partial_minutes": partial,
                "credited_minutes": applied,
            })
        visible = [task for task in members if not task.get("cleared_at")]
        representative = next((task for task in visible if task.get("user_status") == "open"),
                              visible[0] if visible else members[0])
        sources.append({
            "key": key,
            "title": str(representative.get("title") or "") if visible else "已完成的准备",
            "mode": mode,
            "estimate_minutes": _prep_estimate(representative, link),
            "credited": source_credited,
            "occurrence_count": len(members),
            "done_count": sum(1 for task in members if task.get("user_status") == "done"),
            "occurrences": occurrences,
        })
    return credited, sources


def projects(tasks, now, store=None):
    result = []
    for t in tasks:
        p = t.get("plan") or {}
        event = t.get("event_start") or {}
        if (t["user_status"] != "open" or snapshot._display_status(t) != "event"
                or not event.get("at") or not p.get("at") or not p.get("minutes")
                or p.get("segments") or p["minutes"] < 1):
            continue
        if t.get("snoozed_until") and dt(t["snoozed_until"]) > now:
            continue
        start = dt(p["at"])
        stop = dt(event["at"])
        date_only = event.get("precision") in ("date", "date_only", "day") or len(event["at"]) == 10
        if date_only:
            stop = midnight(stop)
        deadline = t.get("deadline") or {}
        if deadline.get("at"):
            end = dt(deadline["at"])
            stop = min(stop, midnight(end) if deadline.get("precision") in ("day","date","date_only") else end)
        saved = p.get("study", {}) or {}
        if stop < midnight(now) or (stop <= now and not saved):
            continue
        manual_done = saved.get("done", 0) or 0
        total = p["minutes"]
        credited, credit_sources = 0, []
        if store is not None:
            try:
                link = event_prep.load_links(store).get(t["id"])
            except Exception:
                link = None
            if link:
                credited, credit_sources = _credit_view(tasks, link, saved, total, manual_done, store)
        done = manual_done + credited
        result.append(dict(id=t["id"], title=t["title"], start=start.isoformat(),
                           until=stop.isoformat(), date_only=date_only, total=total,
                           done=done, manual_done=manual_done, credited=credited,
                           credit_sources=credit_sources, left=total-done,
                           saved=saved.get("parts", []),
                           scheduled=saved.get("scheduled", False),
                           undoable="previous" in saved and saved.get("limit")==stop.isoformat(),
                           changed=bool(saved and saved.get("limit")!=stop.isoformat()),
                           elapsed=sum(1 for part in saved.get("parts",[])
                                       if dt(part["at"])+part["minutes"]*MIN <= now)))
    return sorted(result, key=lambda r:(r["until"], r["id"]))


def extend_week(result, payload, tasks, now):
    """Only preparation repeats confirmed availability. Ordinary proposals stay seven-day."""
    from .timetable import expand_timetable
    from .ics import parse_ics
    weeks = payload.get("prep_weeks",1)
    if type(weeks)!=int or weeks not in (1,2,4,8):
        raise Conflict("准备计划仅支持 1、2、4 或 8 周")
    if weeks==1:
        return result
    base = midnight(now)
    edge = base+7*DAY
    end = base+7*weeks*DAY
    dates = list(result["available"])
    for n in range(1,weeks):
        for slot in result["available"]:
            if base<=dt(slot["start"])<edge:
                dates.append({k:(dt(slot[k])+7*n*DAY).isoformat() for k in ("start","end")})
    busy = list(result["busy"])
    start_min = int(base.timestamp()//60)
    busy.extend(block for block in expand_timetable(payload,now=start_min,days=weeks*7)["busy"]
                if dt(block["end"])>edge)
    if payload.get("ics_text") and payload.get("ics_include"):
        busy.extend(parse_ics(payload["ics_text"],window_start=int(edge.timestamp()//60),
                              window_end=int(end.timestamp()//60))["events"])
    for t in tasks:
        if t["user_status"]!="open":
            continue
        p=t["plan"]
        for i,s in enumerate(p.get("study",{}).get("parts",[])):
            a=dt(s["at"])
            if a>=edge:
                busy.append({"id":f"prep:{t['id']}:{i}","start":s["at"],"end":(a+s["minutes"]*MIN).isoformat()})
        for s in p.get("segments",[]):
            if not s.get("result") and dt(s["at"])>=edge:
                busy.append({"start":s["at"],"end":(dt(s["at"])+s["minutes"]*MIN).isoformat()})
        event=t.get("event_start") or {}
        if event.get("at") and edge<=dt(event["at"])<end:
            at=dt(event["at"])
            length=(payload.get("durations") or {}).get(t["id"])
            a,b=(at,at+length*MIN) if length else (midnight(at),midnight(at)+DAY)
            busy.append({"start":a.isoformat(),"end":b.isoformat()})
    return dict(result,available=dates,busy=busy,prep_weeks=weeks)


def free_windows(project, result, tasks, now):
    """Intersect the user's windows with safe dates and subtract occupied intervals."""
    begin = max(dt(project["start"]), now + MIN)
    limit = min(dt(project["until"]), midnight(now) + 7*result.get("prep_weeks",1)*DAY)
    forbidden = []
    for block in [*result["busy"], *result["proposal"]["blocks"]]:
        if str(block.get("id","")).startswith("prep:" + project["id"] + ":"):
            continue
        forbidden.append((dt(block.get("grid_start") or block["start"]),
                          dt(block.get("grid_end") or block["end"])))
    # Missing end times and date-only appointments cannot be treated as free time.
    missing = {m["task_id"] for m in result["coverage"]["missing"] if m["field"] == "event_duration"}
    for t in tasks:
        if t["user_status"] != "open":
            continue
        event = t.get("event_start") or {}
        if event.get("at") and (t["id"] in missing or event.get("precision") in ("date","date_only","day")):
            day = midnight(dt(event["at"]))
            forbidden.append((day, day+DAY))
        plan = t.get("plan") or {}
        if (t["id"] != project["id"] and plan.get("at") and not plan.get("study",{}).get("scheduled")
                and not plan.get("segments")):
            start = dt(plan["at"])
            forbidden.append((start, start + (plan.get("minutes") or 15)*MIN))
    stop = result.get("requested",{}).get("stop_at")
    if stop:
        forbidden.append((dt(stop), midnight(now)+DAY))
    free = {}
    last = begin
    for window in sorted(result["available"],key=lambda w:w["start"]):
        a,b = max(dt(window["start"]),last), min(dt(window["end"]),limit)
        if b <= a:
            continue
        last = b
        spans = [(a,b)]
        for lo,hi in forbidden:
            spans = [(s,e) for x,y in spans for s,e in ((x,min(y,lo)),(max(x,hi),y)) if s<e]
        for s,e in spans:
            s = midnight(s) + ceil((s-midnight(s))/(15*MIN))*15*MIN
            while s < e:
                end = min(e,midnight(s)+DAY)
                if end-s >= MIN:
                    free.setdefault(s.date(),[]).append((s,end))
                s = end
    return free


def allocate(windows, budget):
    out = []
    for start,end in windows:
        while budget > 0:
            available = int((end-start)//MIN)
            # Spread a short tail across the session (165 -> 60 / 60 / 45).
            count = ceil(budget/75)
            balanced = 15*ceil(budget/count/15) if available >= budget+15*(count-1) else 75
            n = min(balanced, budget, available)
            if n < 15 and n < budget:
                break
            out.append({"at":start.isoformat(timespec="seconds"),"minutes":n})
            budget -= n
            start += (n+15)*MIN
            if start >= end:
                break
    return out


def offers(store, payload, result, now=None):
    if result["mode"] != "real" or payload.get("days",7)!=7:
        return []
    now = adoption._clock(now)
    tasks = store.list_tasks()
    rows = projects(tasks,now,store)
    result = extend_week(result,payload,tasks,now) if rows else result
    span = 7*result.get("prep_weeks",1)
    for r in rows:
        r["span"]=span
        r.update(parts=[], reason="", later=0, pace=0, shortfall=0, fingerprint=None)
        if not r["left"]:
            r["reason"] = "准备已完成。正式日程仍保留。"
            continue
        if not payload.get("availability"):
            r["reason"] = "请在可用时间页添加时段。"
            continue
        free = free_windows(r,result,tasks,now)
        r["collisions"] = sum(1 for p in r["saved"] if dt(p["at"])>now and not any(
            lo <= dt(p["at"]) and dt(p["at"])+MIN*p["minutes"] <= hi
            for lo,hi in free.get(dt(p["at"]).date(),[])))
        end = dt(r["until"])
        later = max(0, ((end-MIN).date()-max((midnight(now)+span*DAY).date(),dt(r["start"]).date())).days+1)
        left = r["left"]
        r["later"] = later
        capacity = {day:sum(p["minutes"] for p in allocate(slots,left)) for day,slots in free.items()}
        r["pace"] = ceil(left/max(1,len(free)+later))
        for i,(day,slots) in enumerate(free.items()):
            # Reserve enough for tight days. Days outside the window are estimates only.
            target = ceil(left / max(1,len(free)-i+later) / 15)*15
            future = sum(v for d,v in capacity.items() if d>day)
            target = max(target, left-future-later*target)
            parts = allocate(slots, min(left,target))
            r["parts"].extend(parts)
            left -= sum(p["minutes"] for p in parts)
        r["shortfall"] = left
        missing = result["coverage"]["missing"]
        partial = not later and left > 0
        if not r["parts"]:
            r["reason"] = "本次没有合适的可用时段，请调整时间或收工目标。"
        elif (not result["verification"]["ok"] or result["status"]=="infeasible"
              or any(m["field"]!="event_duration" for m in missing)
              or (result.get("m2") or {}).get("incomplete_reasons")
              or (result["status"]=="unknown" and result["classification"]!="missing_data")):
            r["reason"] = "仅供参考，请先核对待办、时间缺口和排程冲突。"
        elif payload.get("travel_enabled") or payload.get("travel_times"):
            r["reason"] = "准备地点未知，无法验证通勤，仅供参考。"
        if any(dt(s["at"])>=midnight(now)+span*DAY for s in r["saved"]):
            r["reason"]="已有更远的准备时段，请扩大周数再替换，避免丢失远期安排。"
        if (r["parts"] and not r["reason"]
                and payload.get("input_revision")==result["input_revision"]):
            r["fingerprint"] = digest([payload,r["id"],r["left"],r["parts"]])
        if partial and not r["reason"]:
            r["reason"] = "准备时间不足，可增加时段再试算，或仅安排下列部分。"
        r["pending"] = result["coverage"]["pending_review"]
        r["skipped_days"] = bool(any(m["field"]=="event_duration" for m in missing))
    return rows


def change(ctx, body):
    store = ctx.store
    action = body.get("operation")
    tid = body.get("task_id")
    if (body.get("confirm") is not True
            or action not in ("schedule","progress","undo","credit","credit_mode")
            or not isinstance(tid,str) or not isinstance(body.get("input_revision"),str)):
        raise ValueError("需要确认和有效的任务版本")
    if action == "schedule":
        p = body.get("preview")
        if not isinstance(p,dict) or p.get("mode")!="real" or p.get("input_revision")!=body["input_revision"]:
            raise ValueError("仅支持当前真实试算")
        preview = service.preview_for_store(store,p,now=ctx.planner_now)
        rows = offers(store,p,preview,ctx.planner_now)
        chosen = next((r for r in rows if r["id"]==tid and r["fingerprint"]
                       and r["fingerprint"]==body.get("fingerprint")),None)
        if not chosen:
            raise Conflict("时间或任务已变化，请重新试算")
    with store._write_scope():
        now = adoption._clock(ctx.planner_now)
        if ctx.runtime.snapshot().get("syncing") or adoption._revision(store,now)!=body["input_revision"]:
            raise Conflict("同步中或任务已变化，请刷新核对")
        t = store.get_task(tid)
        all_tasks = store.list_tasks()
        rows = [r for r in projects(all_tasks,now,store) if r["id"]==tid] if t else []
        if not rows:
            raise Conflict("该准备计划已失效")
        item = rows[0]
        plan = t["plan"]
        old = plan.get("study",{})
        if action == "credit_mode":
            source = next((s for s in item.get("credit_sources", [])
                           if s["key"] == body.get("source_key")), None)
            if source is None:
                raise Conflict("这项准备不属于当前考试，或已经不存在")
            mode = body.get("mode")
            if mode not in ("counted", "separate"):
                raise ValueError("请明确选择是否计入总复习目标")
            return _set_credit_mode(store, tid, source, mode, now)
        state = dict(done=item["manual_done"],parts=item["saved"],scheduled=item["scheduled"])
        if isinstance(old.get("credits"), dict) and old["credits"]:
            state["credits"] = dict(old["credits"])
        key = uuid4().hex
        updated = dict(plan)
        if action == "undo":
            if not item["undoable"]:
                raise Conflict("无法撤销，请核对正式时间")
            previous = old["previous"]
            if previous is None:
                updated.pop("study")
            else:
                updated["study"] = dict(previous, token=key,limit=item["until"])
        else:
            new = dict(state,token=key,limit=item["until"])
            if not item["changed"]:
                new["previous"] = state if old else None
            if action=="schedule":
                if dt(chosen["parts"][0]["at"]) <= now:
                    raise Conflict("时段已开始，请重新试算")
                new.update(parts=chosen["parts"],scheduled=True)
            elif action == "credit":
                occurrence_id = body.get("occurrence_id")
                minutes = body.get("minutes")
                chosen = next((s for s in item.get("credit_sources", [])
                               if s["mode"] == "counted"
                               and any(o["id"] == occurrence_id for o in s["occurrences"])), None)
                if chosen is None:
                    raise Conflict("请先把这项每日准备明确设为计入总复习目标")
                occurrence = next(o for o in chosen["occurrences"] if o["id"] == occurrence_id)
                if occurrence["user_status"] != "open":
                    raise Conflict("该次准备已处理，请先恢复为待办再记录部分进度")
                estimate = occurrence["estimate_minutes"]
                if type(minutes) is not int or isinstance(minutes, bool) or not 0 <= minutes < estimate:
                    raise ValueError("部分完成分钟数应在 0 到该次估时之间；全部完成请直接完成准备任务")
                credits = dict(old.get("credits") or {})
                if minutes:
                    credits[occurrence_id] = minutes
                else:
                    credits.pop(occurrence_id, None)
                new.pop("credits", None)
                if credits:
                    new["credits"] = credits
                new.update(done=item["manual_done"],parts=item["saved"],scheduled=item["scheduled"])
            else:
                done = body.get("done")
                if type(done)!=int or not item["done"] < done <= item["total"]:
                    raise ValueError("累计时长不正确")
                manual = done - item["credited"]
                if manual < 0:
                    raise ValueError("累计时长不能小于已计入的每日准备进度")
                remaining = item["total"]-done
                keep = []
                for part in item["saved"]:
                    if dt(part["at"]) <= now or not remaining:
                        continue
                    n = min(remaining,part["minutes"])
                    keep.append(dict(part,minutes=n))
                    remaining -= n
                new.update(done=manual,parts=keep,scheduled=item["scheduled"] or done==item["total"])
            updated["study"] = new
        adoption._plan_tx(store,tid,plan,updated,now.isoformat(timespec="seconds"),key,action=="undo")
        return {"ok":True,"operation":action}


def _set_credit_mode(store, event_id, source, mode, now):
    """Persist the user's explicit choice for one preparation series."""
    link = event_prep.load_links(store).get(event_id)
    if not isinstance(link, dict) or link.get("template_id") not in event_prep.TEMPLATES:
        raise Conflict("准备任务关联已变化，请刷新核对")
    raw = link.get("study_credit")
    decisions = dict(raw) if isinstance(raw, dict) else {}
    previous = decisions.get(source["key"])
    record = dict(previous) if isinstance(previous, dict) else {}
    record["mode"] = mode
    record["decided_at"] = now.isoformat(timespec="seconds")
    if mode == "counted":
        # Only completions after this choice count.  Already-done records are
        # kept in the baseline; they are never merged silently or twice.
        record["baseline"] = {
            occurrence["id"]: _latest_done_event(store, occurrence["id"])
            for occurrence in source["occurrences"]
            if occurrence.get("user_status") == "done"
        }
    else:
        record.pop("baseline", None)
    decisions[source["key"]] = record
    link["study_credit"] = decisions
    store.conn.execute(
        "UPDATE app_meta SET value=? WHERE key=?",
        (json.dumps(link, ensure_ascii=False), event_prep.LINK_PREFIX + event_id),
    )
    if store.conn.execute("SELECT changes()").fetchone()[0] != 1:
        raise Conflict("准备任务关联已变化，请刷新核对")
    return {"ok": True, "operation": "credit_mode", "source_key": source["key"], "mode": mode}


def decorate_tasks(store, tasks, now):
    """Attach derived credit progress to serialized tasks for /api/state.

    The stored ``plan.study.done`` is the manual base only.  The main task
    card and the prep panel must show the same total as the planner's
    ``preparation`` rows, so this writes only to the response dictionaries.
    """
    try:
        rows = projects(tasks, adoption._clock(now), store)
    except Exception:
        return
    by_id = {str(task.get("id")): task for task in tasks}
    for row in rows:
        event = by_id.get(row["id"])
        if event is None:
            continue
        plan = event.get("plan") or {}
        study = plan.get("study")
        if isinstance(study, dict):
            shown = dict(study)
            shown["done"] = row["done"]
            shown["manual_done"] = row["manual_done"]
            shown["credited"] = row["credited"]
            event["plan"] = dict(plan, study=shown)
        event["study_credit"] = {
            "total": row["total"], "done": row["done"], "left": row["left"],
            "manual_done": row["manual_done"], "credited": row["credited"],
            "sources": row["credit_sources"],
        }
        for source in row["credit_sources"]:
            for occurrence in source["occurrences"]:
                item = by_id.get(occurrence["id"])
                if item is None:
                    continue
                item["study_credit_task"] = {
                    "event_id": row["id"],
                    "event_title": row["title"],
                    "source_key": source["key"],
                    "mode": source["mode"],
                    "estimate_minutes": occurrence["estimate_minutes"],
                    "credited_minutes": occurrence["credited_minutes"],
                    "completed_at": occurrence.get("completed_at"),
                }
