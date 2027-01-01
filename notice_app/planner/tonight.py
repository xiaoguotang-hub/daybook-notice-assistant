"""Independent tonight verdict. Never used to authorize adoption."""
from dataclasses import replace

from . import timeutil as tm
from .explain import make_stop_constraint
from .m2_explain import build_m2_conflicts
from .m2_model import _travel_required
from .m2_solver import solve_m2
from .m2_verify import verify_m2_result
from .snapshot import _parse_store_time


def _today_model(model, end):
    busy = [b for b in model.busy if b["start"] < end and b["end"] > model.now]
    ids = {b["id"] for b in busy}
    conflicts = [c for c in model.fixed_conflicts
                 if all(c.get(k) is None or c[k] in ids for k in ("a_id", "b_id"))]
    tasks = {t["id"]: t for t in model.tasks}
    # Include prerequisites even when their own deadlines are later.
    required = {k for k, t in tasks.items() if t["deadline"] <= end}
    pending = list(required | {k for k,t in tasks.items()
                               if any(j["start"] < end for j in t["locked_jobs"])})
    while pending:
        for dep in tasks[pending.pop()].get("depends_on", []):
            if dep in tasks and dep not in required:
                required.add(dep)
                pending.append(dep)
    selected = []
    for k, task in tasks.items():
        locks = [j for j in task["locked_jobs"] if j["start"] < end]
        if k in required:
            selected.append(task)
        elif locks:
            # Future deadline: only the explicitly locked parts belong to today.
            selected.append(dict(task, locked_jobs=locks, chunk_options=[[]],
                                 remaining_minutes=0, total_minutes=sum(j["end"]-j["start"] for j in locks)))
    kept = {t["id"] for t in selected}
    windows = [dict(w, end=min(end,w["end"])) for w in model.available
               if w["start"] < end and w["end"] > model.now]
    return replace(model, tasks=selected, busy=busy, fixed_conflicts=conflicts,
                   base=replace(model.base, available=windows, busy=busy, tasks=selected),
                   incomplete_reasons=[r for r in model.incomplete_reasons if r.partition(":")[2] in kept])


def _gaps(mapping, end):
    sources = {t["id"]:t for t in mapping["all_tasks"]}
    today = tm.local_date(end-1).isoformat()
    for item in mapping["missing"] + mapping["pending_review"] + mapping["outside_window"] + mapping["snoozed"]:
        t = sources.get(item.get("task_id"), {})
        if item.get("reason") == "past_event":
            continue
        if item.get("reason") == "prep_bound_passed":
            yield item
            continue
        dates = [_parse_store_time(t.get(k)) for k in ("deadline","event_start","plan")]
        anchor = (t.get("recurrence") or {}).get("anchor_date")
        if item in mapping["outside_window"] and not (dates[2] and mapping["now"] <= dates[2] < end):
            continue
        if (any(d is not None and d < end for d in dates) or (anchor and anchor <= today)
                or (not any(dates) and not anchor and item in mapping["missing"])):
            yield item


def _later_finish(day, stop, options):
    """Suggest only a verified same-day plan, using the same availability."""
    if not stop:
        return None
    alt = solve_m2(day, options=options)
    if alt["status"] != "feasible":
        return None
    finish = max([alt["finish_minutes"], *(b["end"] for b in day.busy)])
    finish = tm.ceil_grid(finish, day.grid)
    if not stop["start"] < finish < tm.next_midnight(day.now):
        return None
    clock = tm.local_clock_text(finish)
    later = make_stop_constraint(stop["date"], clock)
    checked = solve_m2(day, stop=later, options=options)
    if checked["status"] != "feasible" or not verify_m2_result(day,checked,stop=later)["ok"]:
        return None
    return dict(at=clock, blocks=checked["blocks"])


def verdict(model, mapping, request, options):
    end = tm.next_midnight(model.now)
    day = _today_model(model, end)
    stop = make_stop_constraint(request["date"],request["at"]) if request else None

    def report(status, headline, reason, **extra):
        return dict(status=status, headline=headline, reason=reason,
                    tone={"free":"ok","feasible":"ok","blocked":"danger"}.get(status,"warn"), **extra)

    if mapping["overdue"]:
        item = mapping["overdue"][0]
        return report("overdue","还有逾期任务待处理",f"「{item['title']}」已过截止时间，请核对完成状态或安排处理时间。")
    gaps = list(_gaps(mapping,end))
    if gaps:
        item = gaps[0]
        return report("unknown","今晚还需核对",f"「{item.get('title') or '待确认事项'}」{item.get('message') or '尚未确认今天的安排。'}")
    if day.fixed_conflicts:
        issue = day.fixed_conflicts[0]
        return report("unknown" if issue.get("reason") in ("location_missing","travel_unknown") else "blocked",
                      "今日固定安排需要核对",issue["message"])
    fixed = max(day.busy, key=lambda b:b["end"], default=None)
    if fixed and stop and fixed["end"] > stop["start"]:
        return report("blocked","有固定安排超过了目标时间",
                      f"「{fixed['title']}」持续至 {tm.iso_text(fixed['end'])[5:16].replace('T',' ')}，晚于你设置的结束时间。")
    if not day.tasks and not fixed:
        return report("free","今天没有待排任务","有新的待办后，可以在这里查看预计完成时间。")
    if not day.available and any(t["remaining_minutes"] for t in day.tasks):
        return report("unknown","今晚没有可用时段","请核对今天剩余的可用时间。")
    result = solve_m2(day, stop=stop, options=options)
    if result["status"] == "feasible" and verify_m2_result(day,result,stop=stop)["ok"]:
        finish = max([model.now, *(b["end_minute"] for b in result["blocks"]), *(b["end"] for b in day.busy)])
        clock = tm.local_clock_text(finish) if finish < end else "次日 " + tm.local_clock_text(finish)
        return report("feasible",f"今天排得下，预计 {clock} 完成",
                      f"今天还有 {len(day.tasks)} 项工作、{len(day.busy)} 段固定安排。仅按今天的要求估算。",
                      finish=clock,blocks=result["blocks"])
    if result["status"] != "infeasible" or day.incomplete_reasons:
        return report("unknown","暂时无法预计完成时间","试算未得出可靠结论，请重试或检查约束。")
    issues = build_m2_conflicts(day,result=result,stop=stop)
    missing = next((c for c in issues if c.get("kind") == "travel_unknown"), None)
    if missing:
        return report("unknown","今日通勤信息待补",missing["message"])
    travel = next((c for c in issues if c.get("kind") == "travel_insufficient"), None)
    issue = travel or (issues[0] if issues else {})
    reason = issue.get("message") or "可用时段、固定安排或依赖存在冲突。"
    suggestion = _later_finish(day, stop, options)
    if suggestion:
        blocks = suggestion["blocks"]
        b = next((x for x in blocks if x["task_id"] == issue.get("task_id")), None)
        if b:
            previous = max((x for x in day.busy if x["end"] <= b["start_minute"]),
                           key=lambda x: x["end"], default=None)
            if previous and day.travel_enabled and not any(
                x["end_minute"] > previous["end"] and x["end_minute"] <= b["start_minute"]
                for x in blocks
            ):
                minutes, _ = _travel_required(True, day.travel, previous.get("location"), b.get("location"))
                if minutes:
                    reason += (f"「{previous['title']}」{tm.local_clock_text(previous['end'])} 结束后，"
                               f"到{b['location']}需 {minutes} 分钟。")
            reason += f"可将「{b['title']}」安排在 {b['start'][11:16]}–{b['end'][11:16]}。"
    headline = "通勤时间不够，按当前目标排不下" if travel else "今天按目标时间排不下"
    return report("blocked", headline, reason, travel=issue.get("travel"), suggestion=suggestion)


def week_risks(model, response, free_minutes):
    """Use the unconstrained week as evidence, not the earlier stop scenario."""
    baseline = response["baseline"] or {}
    if baseline.get("status") != "infeasible":
        return []
    ids = {b["task_id"]:b.get("reason") for b in baseline.get("blocked_tasks",[])}
    busy = [(b["start"],b["end"]) for b in model.busy]
    risks = []
    for t in model.tasks:
        need = t["remaining_minutes"]
        start = max(model.now,t.get("release_at") or model.now)
        cap = free_minutes(model.available,busy,start,t["effective_deadline"])
        if need <= cap and t["id"] not in ids:
            continue
        date = tm.local_date(t["deadline"]-1).isoformat()
        minimum = t["split_spec"].get("min_chunk_minutes") or t.get("chunk_minutes")
        note = f"需 {need} 分钟，单段至少 {minimum} 分钟" if need else "锁定时段存在冲突"
        if need > cap:
            note += f"，可用至多 {cap} 分钟，至少差 {need-cap} 分钟"
        elif ids.get(t["id"]) == "travel_insufficient":
            note += "，通勤时间不够"
        elif ids.get(t["id"]) == "travel_unknown":
            note += "，通勤信息不完整"
        elif need:
            note += "，未找到满足约束的时段"
        risks.append(dict(date=date,task_id=t["id"],title=t["title"],detail=note))
    return sorted(risks,key=lambda r:r["date"])

