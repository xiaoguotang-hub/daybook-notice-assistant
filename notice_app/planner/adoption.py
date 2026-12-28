"""M3: explicit, atomic adoption of verified work segments into personal plans."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta

from ..insights import plan_details
from ..store import SHANGHAI
from . import service, snapshot

PREFIX = "planner_action:"


class Conflict(ValueError):
    """An old preview or action must be reviewed before changing plans."""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _clock(now):
    return now or datetime.now(SHANGHAI)


def _revision(store, now):
    return snapshot._revision(store.list_tasks(), store.list_sources(),
                              now=int(now.timestamp() // 60), days=7)


def _read(store, key):
    raw = store.get_meta(PREFIX + key)
    return json.loads(raw) if raw else None


def _save(store, action):
    store.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
                       (PREFIX + action["id"], json.dumps(action, ensure_ascii=False)))


def _plan_tx(store, tid, before, plan, stamp, action_id, undo=False):
    # Keep the existing plan:<id> contract. No change to snooze or official time.
    key = "plan:" + tid
    if plan:
        store.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
                           (key, json.dumps(plan, ensure_ascii=False)))
    else:
        store.conn.execute("DELETE FROM app_meta WHERE key=?", (key,))
    store.conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (stamp, tid))
    store._record_task_event_tx(tid, "user_plan", stamp, {
        "before": before, "plan": plan, "adoption": action_id, "undo": undo,
    })


def _targets(option, tasks, now):
    grouped = {}
    for b in option["blocks"]:
        if b.get("virtual"):
            continue
        tid = b["task_id"]
        task = tasks.get(tid)
        if not task or task["user_status"] != "open" or snapshot._display_status(task) != "must_do":
            raise Conflict("任务状态已改变，请重新试算")
        start = datetime.fromisoformat(b["start"])
        end = datetime.fromisoformat(b["end"])
        mins = b["real_minutes"]
        old = task.get("plan") or {}
        if old.get("at"):
            if (datetime.fromisoformat(old["at"]) != start or old.get("minutes") != mins):
                raise Conflict("已有个人计划受保护，请先在任务中调整时间或时长")
            continue
        limit = plan_details(task)["limit"]
        # A deadline-free task (e.g. an estimate-only event-prep task) has no
        # formal limit to exceed; the solver already bounded its blocks by the
        # planning window.  Tasks with a limit keep the strict original check.
        if (limit and end > datetime.fromisoformat(limit)) or start <= now:
            raise Conflict("存在已经开始或超出正式时间的工作段，请重新试算")
        release = task.get("prep_release")
        if isinstance(release, str) and release:
            try:
                release_at = datetime.fromisoformat(release)
            except ValueError:
                release_at = None
            if release_at is not None and start < release_at:
                raise Conflict("工作段早于该份准备所属的日期，请重新试算")
        if type(mins) is not int or mins < 1 or start + timedelta(minutes=mins) > end:
            raise Conflict("工作段时长不一致")
        grouped.setdefault(tid, []).append({"at": b["start"], "minutes": mins,
                                          "location": b.get("location") or "", "locked":bool(b.get("locked"))})
    if not grouped:
        raise Conflict("没有可新增的工作段。固定活动和已有计划会保留原样。")
    return {tid: sorted(parts, key=lambda p:p["at"]) for tid,parts in sorted(grouped.items())}


def offer(store, payload, result, now=None):
    """No writes, no pending tickets. The same offer is recomputed on confirmation."""
    info = {"choices": [], "reason": ""}
    if result.get("mode") != "real":
        info["reason"] = "样例仅供体验"
    elif payload.get("days", 7) != 7 or not payload.get("availability"):
        info["reason"] = "请确认七天视窗内的可用时段"
    elif result["coverage"].get("unknown"):
        missing = result["coverage"].get("missing") or []
        first = missing[0] if missing else {}
        info["reason"] = ("请先核对「" + first.get("title", "事项") + "」的时间或估时。" +
                          first.get("message", "请在下方补齐缺少的信息。"))
    elif result["coverage"].get("pending_review"):
        info["reason"] = "还有通知待核对，请先在主页确认这些事项。"
    elif not result["data_complete"]:
        info["reason"] = "排程约束不完整，请先核对下方的冲突和缺失信息。" 
    elif not result["verification"]["ok"] or result["status"] != "feasible":
        info["reason"] = "当前假设尚无可采用的解，请先调整收工时间或可用时段"
    elif payload.get("input_revision") != result["input_revision"]:
        info["reason"] = "请刷新任务快照"
    if info["reason"]:
        return info
    tasks = {t["id"]:t for t in store.list_tasks()}
    try:
        snapshot.attach_prep_bounds(
            store, list(tasks.values()), now=int(_clock(now).timestamp() // 60)
        )
    except Exception:
        # A broken optional prep link must never block ordinary adoption.
        pass
    stop = (result.get("requested") or {}).get("stop_minute")
    variants = [("proposal", "当前试排", result["proposal"])]
    for candidate in result.get("candidates") or []:
        if candidate["verification"]["ok"] and candidate["status"] == "feasible":
            variants.append((candidate["id"],candidate["label"],candidate))
    for key,label,option in variants:
        # M2 comparison candidates may ignore the requested stop.
        if option.get("proof") in ("timeout", "model_truncated"):
            if not info["choices"]:
                info["reason"] = "试算超时或超过搜索上限，请简化约束后重新试算。"
            continue
        if stop is not None and (option.get("finish_minutes") or 0) > stop:
            continue
        try:
            target = _targets(option, tasks, _clock(now))
        except Conflict as exc:
            if not info["choices"]:
                info["reason"] = str(exc)
            continue
        entries = [{"id": tid, "title": tasks[tid]["title"], "parts": parts}
                   for tid,parts in target.items()]
        if any(other["entries"] == entries for other in info["choices"]):
            continue
        info["choices"].append({"id":key, "label":label, "entries":entries,
                                "fingerprint":digest([payload,key,entries])})
        info["reason"] = ""
    return info


def _can_undo(store, action, now):
    if not action or action.get("undone"):
        return False
    for tid, item in action["items"].items():
        t = store.get_task(tid)
        if (not t or t["user_status"] != "open" or t["plan"] != item["after"]
                or t.get("deadline") != item["deadline"] or t.get("event_start") != item["event_start"]
                or datetime.fromisoformat(t["plan"]["at"]) <= now):
            return False
        last = store.conn.execute("SELECT max(id) FROM task_events WHERE task_id=?", (tid,)).fetchone()[0]
        if last != item["event"]:
            return False
    return True


def history(store, now=None):
    with store._lock:
        actions = []
        for row in store.conn.execute("SELECT value FROM app_meta WHERE key GLOB 'planner_action:*' "
                                      "ORDER BY rowid DESC LIMIT 20"):
            a = json.loads(row[0])
            if a.get("undone"):
                continue
            actions.append({"id":a["id"], "at":a["at"], "tasks":len(a["items"]),
                            "titles":[i["title"] for i in a["items"].values()],
                            "undoable":_can_undo(store,a,_clock(now))})
        return actions


def _response(a):
    return {"ok":True,"action_id":a["id"],"undone":bool(a.get("undone")),
            "tasks":len(a["items"]), "segments":sum(len(x["after"]["segments"]) for x in a["items"].values())}


def change(ctx, body, *, undo=False):
    store = ctx.store
    key = body.get("action_id")
    if not isinstance(key,str) or not re.fullmatch("[A-Za-z0-9_-]{12,80}", key) or body.get("confirm") is not True:
        raise ValueError("需要明确确认和有效的操作编号")
    signature = digest(body)
    if not undo:
        def replay():
            saved = _read(store,key)
            if saved:
                if saved["signature"] != signature:
                    raise Conflict("操作编号已使用，请重新试算")
                return _response(saved)
            return None

        saved = _read(store,key)
        if saved:
            if saved["signature"] != signature:
                raise Conflict("操作编号已使用，请重新试算")
            return _response(saved)
        payload = body.get("preview")
        if not isinstance(payload,dict) or payload.get("mode") != "real":
            raise ValueError("仅支持真实任务试排")
        if ctx.runtime.snapshot().get("syncing"):
            raise Conflict("同步中，请稍后重新试算")
        # Never accept client-generated work intervals. Solve without the DB write lock.
        try:
            result = service.preview_for_store(store, payload, now=ctx.planner_now)
            available = offer(store,payload,result,ctx.planner_now)
        except service.StaleRevisionError:
            # A same-action request may have committed while this one was
            # solving.  Re-check its receipt before reporting a conflict.
            replay_result = replay()
            if replay_result is not None:
                return replay_result
            raise
        chosen = next((x for x in available["choices"] if x["fingerprint"] == body.get("fingerprint")),None)
        if chosen is None:
            # A concurrent duplicate with the same action_id may have committed
            # after our first receipt check and before/while we recomputed.
            # In that case the idempotent answer is the stored success, not 409.
            replay_result = replay()
            if replay_result is not None:
                return replay_result
            raise Conflict(available["reason"] or "方案已变化，请重新试算")
    with store._write_scope():
        now = _clock(ctx.planner_now)
        stamp = now.isoformat(timespec="seconds")
        saved = _read(store,key)
        if ctx.runtime.snapshot().get("syncing"):
            raise Conflict("同步中，未修改计划")
        if undo:
            if saved and saved.get("undone"):
                return _response(saved)
            if not _can_undo(store, saved, now):
                raise Conflict("计划已开始、已变更或不存在，无法整批撤销")
            for tid,item in saved["items"].items():
                _plan_tx(store, tid, item["after"], item["before"], stamp, key, True)
            saved["undone"] = stamp
            _save(store,saved)
            return _response(saved)
        if saved:
            if saved["signature"] != signature:
                raise Conflict("操作编号已使用")
            return _response(saved)
        if _revision(store,now) != result["input_revision"]:
            raise Conflict("任务或同步状态发生变化，未写入，请重新试算")
        action = {"id":key, "at":stamp, "signature":signature, "items":{}}
        for entry in chosen["entries"]:
            tid = entry["id"]
            task = store.get_task(tid)
            first = entry["parts"][0]
            if task["plan"].get("at") or datetime.fromisoformat(first["at"]) <= now:
                raise Conflict("原计划已变化或已到开始时间")
            plan = {"at":first["at"], "minutes":first["minutes"],
                    "segments":entry["parts"], "adoption":key,
                    "original_limit":plan_details(task)["limit"],
                    "rule":(payload.get("task_rules") or {}).get(tid,{})}
            _plan_tx(store,tid,task["plan"],plan,stamp,key)
            action["items"][tid] = dict(before=task["plan"], after=plan, title=task["title"],
                                        deadline=task["deadline"], event_start=task["event_start"],
                                        event=store.conn.execute("SELECT max(id) FROM task_events WHERE task_id=?",(tid,)).fetchone()[0])
        _save(store,action)
        return _response(action)
