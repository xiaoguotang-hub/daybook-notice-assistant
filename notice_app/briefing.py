"""A local, durable inbox of changes from successful sync transactions.

The brief contains event references and counters only. Titles and due dates
are resolved from current tasks so completed, postponed and edited tasks
cannot leave misleading copies behind. No second model request is needed.
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import uuid4

KEY = "briefing:v1"
TIMES = ("deadline", "event_start")
FIELDS = ("title", "action", "steps", *TIMES, "ai_status")


def _read(store):
    return json.loads(store.get_meta(KEY) or "{}")


def _save_tx(store, data):
    store.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
                       (KEY, json.dumps(data, ensure_ascii=False, separators=(",", ":"))))


def _complete(data, stamp, interrupted=False):
    run = data.pop("running")
    updates = run.pop("items")
    data.setdefault("entries", {}).update(updates)
    run["finished_at"] = stamp
    run["interrupted"] = interrupted
    run["failed"] = max(0, run["total"] - run["ok"])
    for kind in ("new", "change", "review"):
        run[kind] = sum(item["kind"] == kind for item in updates.values())
    data["last"] = run


def recover(store):
    """Preserve committed groups after an unexpected shutdown, without resync."""
    with store._lock, store.conn:
        data = _read(store)
        if "running" in data:
            _complete(data, data["running"]["started_at"], interrupted=True)
            _save_tx(store, data)


@contextmanager
def cycle(store, sources, scope, clock):
    from . import coverage
    from .visual import is_visual

    if not sources:
        yield {}
        return
    with store._lock, store.conn:
        data = _read(store)
        source_ids = {s["id"] for s in sources}
        data["running"] = dict(id=uuid4().hex, scope=scope, started_at=clock(),
                               total=len(source_ids), ok=0, messages=0, wechat=0, qq=0,
                               partial=0, items={})
        _save_tx(store, data)
        coverage.begin_tx(store, [s for s in sources if is_visual(s)])
    interrupted = True
    stats = {}
    try:
        yield stats
        interrupted = False
    finally:
        with store._lock, store.conn:
            data = _read(store)
            data["running"].update(stats)
            _complete(data, clock(), interrupted=interrupted)
            from .reliability import count
            last=data["last"]
            # Ensure the counter and cycle summary commit together.
            _save_tx(store,data)
            count(store,attempts=last["total"],ok=last["ok"],restored=last.get("restored",0))
            # Keep the latest revision per open task, including unread items
            # from older runs. Never replay historical tasks on installation.
            opened = {r[0] for r in store.conn.execute("SELECT id FROM tasks WHERE user_status='open'")}
            for key in ("entries", "seen"):
                data[key] = {k:v for k,v in data.get(key, {}).items() if k in opened}
            _save_tx(store, data)


def _meaningful(changes):
    for field in FIELDS:
        if field not in changes:
            continue
        old, new = changes[field]
        if field in TIMES:
            old, new = (old or {}).get("at"), (new or {}).get("at")
        if old != new:
            return True
    return False


def record_tx(store, source_id, since, count):
    """Capture only this commit's task events, never interleaved user edits."""
    data = _read(store)
    run = data.get("running")
    if not run:
        return
    platform = store.conn.execute("SELECT source FROM sources WHERE id=?", (source_id,)).fetchone()[0]
    run["ok"] += 1
    run["messages"] += count
    run[platform] += count
    if platform == "qq":
        gaps = json.loads(store.get_meta(f"qq_gaps:{source_id}") or "{}")
        if gaps:
            run["qq_gaps"] = run.get("qq_gaps",0) + len(gaps)
    if platform == "wechat":
        from .coverage import load
        info = load(store, source_id)
        if info.get("restored"):
            run["restored"] = run.get("restored",0)+1
        if info.get("clues") or info.get("missing") or info.get("warning"):
            run["partial"] += 1
    for event in store.conn.execute(
        """SELECT * FROM task_events WHERE id>? AND kind IN
           ('created','updated','notice_auto','notice_pending') ORDER BY id""", (since,)
    ):
        tid, key = event["task_id"], event["kind"]
        current = run["items"].get(tid, {})
        detail = json.loads(event["detail_json"] or "{}")
        if key == "updated":
            if not _meaningful(detail) or current.get("notice_id"):
                continue
        item = dict(run=run["id"], event=event["id"], source_id=source_id,
                    kind="new" if key == "created" or current.get("kind") == "new" else "change")
        if key.startswith("notice_"):
            item["notice_id"] = event["id"]
            if key == "notice_pending" and item["kind"] != "new":
                item["kind"] = "review"
        run["items"][tid] = item
    _save_tx(store, data)


def _when(point, tz):
    try:
        dt = datetime.fromisoformat((point or {}).get("at", ""))
        return dt.astimezone(tz) if dt.tzinfo else None
    except (TypeError, ValueError):
        return None


def build(store, tasks, changes, now):
    """Daily priorities are independent of the latest sync's activity totals."""
    data = _read(store)
    last = data.get("last")
    notices = {}
    for change in changes:
        notices.setdefault(change["task_id"], change)
    items = []
    for t in tasks:
        if t["user_status"] != "open" or t.get("snooze_active"):
            continue
        tid = t["id"]
        entry = data.get("entries", {}).get(tid, {})
        change = notices.get(tid)
        review = t["display_status"] == "needs_review"
        due, event = (_when(t.get(k), now.tzinfo) for k in TIMES)
        plan = _when(t.get("plan"), now.tzinfo)
        if not due and event and event < now and not review and not change:
            continue
        # A notice already handled via the change panel needs no second decision.
        if entry.get("notice_id") and not change and entry["kind"] != "new":
            entry = {}
        points = [(time, key) for time, key in ((due, "deadline"), (event, "event_start"))
                  if time and (key == "deadline" or time >= now)]
        at, key = min(points) if points else (None, None)
        urgent = bool(at and not review and at <= now + timedelta(hours=24))
        planned = bool(plan and plan.date() == now.date() and not review)
        conflict = bool((t.get("plan_info") or {}).get("conflict"))
        if not (entry or change or urgent or planned or conflict):
            continue
        pending = bool(change and not change["auto"])
        if pending or review:
            category = "review"
        elif change or entry.get("kind") == "change":
            category = "change"
        elif urgent:
            category = "urgent"
        elif conflict or planned:
            category = "plan"
        else:
            category = "new"
        # Acknowledging an old browser tab cannot mark a later revision read.
        day = now.date().isoformat() if urgent or planned or conflict else ""
        identity = [tid, entry.get("run"), entry.get("event"), change and change["id"],
                    category, day, str(at), str(plan), urgent, bool(due and due <= now)]
        token = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
        items.append(dict(task_id=tid, title=t["title"], category=category, urgent=urgent,
                          overdue=bool(not review and due and due <= now), planned=planned,
                          conflict=conflict, point=key, at=at.isoformat() if at else None,
                          notice_id=change and change["id"], token=token,
                          previous=bool(entry and last and entry["run"] != last["id"]),
                          read=data.get("seen", {}).get(tid) == token))
    items.sort(key=lambda x: (x["read"], not x["urgent"],
                              {"change":0,"review":1,"plan":2,"new":3}.get(x["category"],0),
                              x["at"] or "9999", x["task_id"]))
    return {"last": last, "items": items, "unread": sum(not i["read"] for i in items)}


def acknowledge(store, tokens, tasks, changes, now):
    allowed = set(tokens)
    with store._lock, store.conn:
        data = _read(store)
        seen = data.setdefault("seen", {})
        count = 0
        for item in build(store, tasks, changes, now)["items"]:
            if item["token"] in allowed and not item["read"]:
                seen[item["task_id"]] = item["token"]
                count += 1
        if count:
            _save_tx(store, data)
        return count
