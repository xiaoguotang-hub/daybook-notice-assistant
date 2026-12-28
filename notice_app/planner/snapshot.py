"""Read-only adapter from the existing notice-assistant Store to planner inputs.

Only SELECT-backed Store methods are used: ``list_tasks`` and ``list_sources``.
Nothing here saves plans, changes task state, starts sync, or calls a model.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import date, datetime, timedelta
from typing import Any

from notice_app import __version__, event_prep

from .input import MAX_CHUNK_MINUTES, ValidationError
from .recurrence_m2 import expand_recurrences
from . import timeutil as tm

GRID_MINUTES = 15
DEFAULT_TEMPLATE_START = "08:00"
DEFAULT_TEMPLATE_END = "23:00"
MAX_DAYS = 7


def _parse_store_time(value: Any) -> int | None:
    """Parse a stored time, treating legacy naive values as Asia/Shanghai."""
    if isinstance(value, dict):
        value = value.get("at")
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if tm._DATE_RE.fullmatch(text):
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=tm.TZ)
    return int(parsed.astimezone(tm.TZ).timestamp() // 60)


def _display_status(task: dict[str, Any]) -> str:
    if task.get("user_status") != "open":
        return str(task.get("user_status") or "")
    if task.get("ai_status") == "needs_review" and task.get("review_confirmed"):
        deadline = task.get("deadline")
        event = task.get("event_start")
        if isinstance(deadline, dict) and deadline.get("at"):
            return "must_do"
        if isinstance(event, dict) and event.get("at"):
            return "event"
    return str(task.get("ai_status") or "")


def _evidence_refs(task: dict[str, Any], *, max_quote: int = 240) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    evidence = task.get("evidence")
    if not isinstance(evidence, list):
        return refs
    for item in evidence:
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "")
        if len(quote) > max_quote:
            quote = quote[:max_quote] + "…"
        refs.append(
            {
                "message_id": item.get("message_id"),
                "platform": item.get("platform"),
                "conversation_name": item.get("conversation_name"),
                "sender_name": item.get("sender_name"),
                "timestamp": item.get("timestamp"),
                "verified": bool(item.get("verified")),
                "quote": quote,
            }
        )
    return refs


def _point_description(point: Any) -> tuple[str | None, int | None, str | None]:
    if isinstance(point, dict):
        at = point.get("at")
        precision = point.get("precision")
    else:
        at = point
        precision = None
    if at is None or (isinstance(at, str) and at.strip().lower() in {"", "unknown", "none"}):
        return None, None, str(precision).lower() if precision else None
    return (str(at), _parse_store_time(at), str(precision).lower() if precision else None)


def _event_start_minute(task: Any) -> int | None:
    """Internal scheduling bound for preparation work: the linked event start.

    Preparation tasks have no official deadline.  They still cannot be done
    after the exam/event has started, so both the first preview and a later
    local re-plan use this same limit.
    """
    if not isinstance(task, dict):
        return None
    point = task.get("event_start")
    _text, minute, precision = _point_description(point)
    if minute is not None:
        return minute
    raw = point.get("at") if isinstance(point, dict) else point
    if isinstance(raw, str) and precision in {"date", "date_only", "day"}:
        try:
            return tm.local_day_start(date.fromisoformat(raw.strip()[:10]))
        except ValueError:
            return None
    return None


def default_template(today: date, days: int) -> list[list[str]]:
    return [
        [
            (today + timedelta(days=offset)).isoformat(),
            DEFAULT_TEMPLATE_START,
            DEFAULT_TEMPLATE_END,
        ]
        for offset in range(days)
    ]


def validate_durations(value: Any) -> dict[str, int]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationError(
            [{"field": "durations", "code": "type", "message": "durations 必须是任务 ID 到分钟数的对象"}]
        )
    result: dict[str, int] = {}
    errors: list[dict[str, str]] = []
    for key, minutes in value.items():
        if not isinstance(key, str) or not key.strip() or len(key) > 160:
            errors.append({"field": "durations", "code": "key", "message": "时长覆盖包含无效任务 ID"})
            continue
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            errors.append(
                {"field": f"durations.{key}", "code": "type", "message": "补充时长必须是整数分钟"}
            )
            continue
        if minutes < 0 or minutes > MAX_CHUNK_MINUTES:
            errors.append(
                {
                    "field": f"durations.{key}",
                    "code": "range",
                    "message": f"补充时长必须在 0–{MAX_CHUNK_MINUTES} 分钟之间",
                }
            )
            continue
        result[key] = minutes
    if errors:
        raise ValidationError(errors)
    return result


DATE_ONLY_PRECISIONS = {"date", "day", "date_only"}


def _event_start_bound(event: dict[str, Any] | None) -> dict[str, Any] | None:
    """Internal arrangement bound derived from a linked event's start.

    A preparation task has no official deadline (its ``deadline`` stays
    ``None``), but it still must be arranged before the linked event starts.
    A date-only event has no reliable start clock, so the bound is the start of
    that day (conservative) and callers add a "please verify" warning.
    """
    if not isinstance(event, dict):
        return None
    point = event.get("event_start")
    if not isinstance(point, dict):
        return None
    raw = point.get("at")
    if not isinstance(raw, str) or not raw.strip():
        return None
    minute = _parse_store_time(raw)
    if minute is None:
        return None
    precision = str(point.get("precision") or "").lower()
    date_only = precision in DATE_ONLY_PRECISIONS or len(raw.strip()) == 10
    if date_only:
        minute = tm.local_day_start(tm.local_date(minute))
    return {"minute": minute, "date_only": date_only}


def prep_anchor_bounds(task: dict[str, Any], *, now: int) -> tuple[int | None, int | None]:
    """Return ``(release, cap)`` for a materialised independent daily occurrence.

    Each occurrence owns its anchor date: it cannot be arranged before that
    day starts and (unless the day is already over) should not be pushed past
    that day.  An overdue occurrence may still be caught up later.
    """
    rule = task.get("recurrence")
    if not isinstance(rule, dict) or rule.get("independent") is not True:
        return None, None
    raw = rule.get("anchor_date")
    if not isinstance(raw, str):
        return None, None
    try:
        anchor = date.fromisoformat(raw)
    except ValueError:
        return None, None
    start = tm.local_day_start(anchor)
    end = tm.local_day_start(anchor + timedelta(days=1))
    release = start if start > now else None
    cap = end if end > now else None
    return release, cap


def prep_bounds(
    store: Any,
    tasks: list[dict[str, Any]] | None = None,
    *,
    links: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Map linked preparation task ids to their event-start arrangement bound.

    Read-only.  The bound is derived from the *current* linked event start so
    rescheduling the event immediately re-validates every preview/adoption.
    """
    try:
        all_tasks = list(tasks) if tasks is not None else store.list_tasks()
    except Exception:
        return {}
    by_id = {str(t.get("id")): t for t in all_tasks if isinstance(t, dict)}
    if links is None:
        try:
            links = event_prep.load_links(store)
        except Exception:
            # ``execution`` hands in a lightweight view without a connection;
            # callers may supply ``prep_links`` there.
            links = getattr(store, "prep_links", None) or {}
    result: dict[str, dict[str, Any]] = {}
    for event_id, link in (links or {}).items():
        event_id = str(event_id)
        event = by_id.get(event_id)
        if event is None:
            try:
                event = store.get_task(event_id)
            except Exception:
                event = None
        bound = _event_start_bound(event)
        if bound is None:
            continue
        entry = {
            "event_id": event_id,
            "event_title": str((event or {}).get("title") or event_id),
            "limit": tm.iso_text(bound["minute"]),
            "minute": bound["minute"],
            "date_only": bound["date_only"],
        }
        for task_id in event_prep.link_task_ids(link):
            result[str(task_id)] = dict(entry)
    return result


def attach_prep_bounds(
    store: Any,
    tasks: list[dict[str, Any]],
    *,
    now: int | None = None,
    links: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Attach the read-only preparation arrangement bound to in-memory tasks.

    ``prep_limit`` is what ``insights.plan_details`` uses as the internal limit
    for manual plans and adopted segments; ``prep_release`` is the earliest
    arrangement day for a materialised daily occurrence.  Official ``deadline``
    fields are never changed.
    """
    bounds = prep_bounds(store, tasks, links=links)
    for task in tasks:
        if not isinstance(task, dict):
            continue
        info = bounds.get(str(task.get("id")))
        if not info:
            continue
        limit_text = info["limit"]
        limit_minute = info["minute"]
        release_text = None
        if now is not None:
            release, cap = prep_anchor_bounds(task, now=now)
            release_text = tm.iso_text(release) if release is not None else None
            if cap is not None and cap < limit_minute:
                limit_minute = cap
                limit_text = tm.iso_text(cap)
        task["prep_limit"] = limit_text
        task["prep_limit_date_only"] = bool(info["date_only"])
        task["prep_release"] = release_text
        task["prep_event_id"] = info["event_id"]
        task["prep_event_title"] = info["event_title"]
    return bounds


def _revision(
    tasks: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    *,
    now: int,
    days: int,
) -> str:
    payload = {
        "version": 1,
        "app_version": __version__,
        "local_day": tm.local_date(now).isoformat(),
        "days": days,
        "tasks": [
            {
                "id": task.get("id"),
                "user_status": task.get("user_status"),
                "ai_status": task.get("ai_status"),
                "review_confirmed": bool(task.get("review_confirmed")),
                "title": task.get("title"),
                "deadline": task.get("deadline"),
                "event_start": task.get("event_start"),
                "plan": task.get("plan") or {},
                "recurrence": task.get("recurrence"),
                "snoozed_until": task.get("snoozed_until"),
                "updated_at": task.get("updated_at"),
            }
            for task in sorted(tasks, key=lambda item: str(item.get("id")))
            if task.get("user_status") == "open"
        ],
        "sources": [
            {
                "id": source.get("id"),
                "enabled": bool(source.get("enabled")),
                "status": (source.get("state") or {}).get("status"),
                "last_until": (source.get("state") or {}).get("last_until"),
                "last_success_at": (source.get("state") or {}).get("last_success_at"),
                "error_code": (source.get("state") or {}).get("error_code"),
            }
            for source in sources
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def map_store(
    store: Any,
    *,
    now: int,
    days: int = 7,
    availability: list[Any] | None = None,
    durations: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Build a planner input from the current Store snapshot without writing."""
    if not 1 <= days <= MAX_DAYS:
        raise ValidationError(
            [{"field": "days", "code": "range", "message": f"days 必须在 1–{MAX_DAYS} 之间"}]
        )
    durations = durations or {}
    today = tm.local_date(now)
    horizon_end = tm.local_day_start(today + timedelta(days=days))
    template = default_template(today, days)
    chosen_available = template if availability is None else availability
    raw: dict[str, Any] = {
        "version": 1,
        "locale": "zh-CN",
        "time_zone": tm.TIME_ZONE,
        "now": tm.iso_text(now),
        "grid_minutes": GRID_MINUTES,
        "buffer_minutes": 0,
        "break_minutes": 0,
        "available": chosen_available,
        "tasks": [],
        "busy": [],
    }
    missing: list[dict[str, Any]] = []
    overdue: list[dict[str, Any]] = []
    pending_review: list[dict[str, Any]] = []
    outside_window: list[dict[str, Any]] = []
    snoozed: list[dict[str, Any]] = []
    protected_plans: list[dict[str, Any]] = []
    recurring: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    other_gaps: list[dict[str, Any]] = []
    included_meta: dict[str, dict[str, Any]] = {}
    # Brief read lock gives one coherent task+source snapshot without writing
    # or holding the lock during any later response assembly.
    lock = getattr(store, "_lock", None)
    if lock is not None:
        with lock:
            all_tasks = store.list_tasks()
            sources = store.list_sources()
    else:
        all_tasks = store.list_tasks()
        sources = store.list_sources()
    # A paused or ended series is not actionable in the planner either.
    # past_end/past_event occurrences stay in the snapshot so they can be
    # reported as outside_window with the existing explanations.
    from ..recurrence import normalize_recurrence
    all_tasks = [
        task for task in all_tasks
        if not (
            (normalize_recurrence(task.get("recurrence")) or {}).get("paused") is True
            or (normalize_recurrence(task.get("recurrence")) or {}).get("ended") is True
        )
    ]
    # A disposable planner view may pass the links it already captured so the
    # first preview and a local re-plan share exactly the same associations.
    links = getattr(store, "prep_links", None)
    if links is None:
        try:
            links = event_prep.load_links(store)
        except Exception:
            # A corrupt optional link must never break planning ordinary tasks.
            links = {}
    by_task_id = {str(task.get("id")): task for task in all_tasks}
    prep_by_task: dict[str, dict[str, Any]] = {}
    for link in (links or {}).values():
        for linked_task_id in event_prep.link_task_ids(link):
            prep_by_task[linked_task_id] = link
    try:
        prep_bounds_by_task = attach_prep_bounds(store, all_tasks, now=now, links=links)
    except Exception:
        prep_bounds_by_task = {}

    def summary(task: dict[str, Any], **extra: Any) -> dict[str, Any]:
        item = {
            "task_id": task.get("id"),
            "title": str(task.get("title") or task.get("id") or "未命名事项"),
            "display_status": _display_status(task),
            "deadline": (task.get("deadline") or {}).get("at") if isinstance(task.get("deadline"), dict) else task.get("deadline"),
            "event_start": (task.get("event_start") or {}).get("at") if isinstance(task.get("event_start"), dict) else task.get("event_start"),
            "plan": dict(task.get("plan") or {}),
        }
        item.update(extra)
        return item

    for task in sorted(all_tasks, key=lambda item: str(item.get("id"))):
        if task.get("user_status") != "open":
            continue
        task_id = str(task.get("id"))
        title = str(task.get("title") or task_id)
        status = _display_status(task)
        prep_link = prep_by_task.get(task_id) if task_id in prep_by_task else None
        is_prep_task = prep_link is not None and status == "must_do"
        if task.get("recurrence"):
            recurring.append(summary(task, reason="recurrence_not_expanded"))
        for index, segment in enumerate((task.get("plan") or {}).get("study",{}).get("parts",[])):
            start = _parse_store_time(segment["at"])
            end = start + segment["minutes"]
            if end > now and start < horizon_end:
                raw["busy"].append({"id":f"prep:{task_id}:{index}", "kind":"protected_plan",
                                    "title":"准备 · " + title, "start":tm.iso_text(start),
                                    "end":tm.iso_text(end), "source_refs":_evidence_refs(task)})
        adopted = (task.get("plan") or {}).get("segments", [])
        if adopted:
            from ..insights import plan_details
            if plan_details(task)["conflict"]:
                missing.append({"task_id":task_id, "title":title, "field":"plan",
                                "reason":"adoption_conflict", "message":"已采用的计划与正式时间冲突，请调整"})
            pending = [s for s in adopted if not s.get("result")]
            end = now
            for index, segment in enumerate(pending):
                start = _parse_store_time(segment["at"])
                end = start + segment["minutes"]
                if end > now and start < horizon_end:
                    raw["busy"].append({
                        "id":f"adopted:{task_id}:{index}", "kind":"protected_plan",
                        "title":"已采用 · " + title, "location":segment.get("location"),
                        "start":tm.iso_text(start), "end":tm.iso_text(end), "source_refs":_evidence_refs(task),
                    })
            if status == "must_do":
                protected_plans.append(summary(task, reason="adopted"))
                work = task["plan"].get("work",{})
                gap = work.get("total",0)-work.get("done",0)-sum(p["minutes"] for p in pending)
                if (pending and end <= now) or gap>0:
                    gap_item = {"task_id":task_id, "title":title, "field":"plan",
                                "reason":"adoption_elapsed",
                                "message":"仍有未安排工时，请重排" if gap>0 else "计划时段已过，请确认完成或调整计划",
                                "unplaced_minutes":max(gap, 0)}
                    # A local repair of one adopted task must not be blocked by
                    # another task's gap.  Report that gap separately instead
                    # of hiding it; other incomplete data still blocks.
                    repair_task = getattr(store, "repair_task", None)
                    if repair_task and repair_task != task_id:
                        other_gaps.append(gap_item)
                    else:
                        missing.append(gap_item)
                # Keep the series template only for the virtual future occurrences.
                deadline = _parse_store_time(task.get("deadline"))
                if task.get("recurrence") and deadline is not None:
                    raw["tasks"].append({"id":task_id, "title":title, "deadline":tm.iso_text(deadline),
                                         "chunk_minutes":work.get("total") or sum(s["minutes"] for s in adopted), "chunk_count":1,
                                         "recurrence":copy.deepcopy(task["recurrence"]),
                                         "evidence_refs":_evidence_refs(task)})
                continue
        snooze_until = _parse_store_time(task.get("snoozed_until"))
        if snooze_until is not None and snooze_until > now:
            snoozed.append(summary(task, reason="snoozed", snoozed_until=task.get("snoozed_until")))
            continue
        if status == "needs_review":
            pending_review.append(summary(task, reason="needs_review"))
            continue
        if status not in {"must_do", "event"}:
            continue
        refs = _evidence_refs(task)
        evidence = "；".join(
            f"{ref.get('conversation_name') or ref.get('platform') or ''} · {ref.get('quote') or ''}".strip(" ·")
            for ref in refs
        )
        if status == "event":
            at_text, event_at, precision = _point_description(task.get("event_start"))
            if event_at is None:
                missing.append(
                    {
                        "task_id": task_id,
                        "title": title,
                        "field": "event_start",
                        "reason": "event_start_missing",
                        "message": "活动只有模糊日期或缺少明确开始时间，未作为固定占位",
                    }
                )
                continue
            if event_at < now:
                outside_window.append(summary(task, reason="past_event"))
                continue
            if event_at >= horizon_end:
                outside_window.append(summary(task, reason="outside_window"))
                continue
            override = durations.get(task_id)
            duration = override
            if duration is None or duration <= 0:
                missing.append(
                    {
                        "task_id": task_id,
                        "title": title,
                        "field": "event_duration",
                        "reason": "event_duration_missing",
                        "message": "活动只知道开始时间，未确认结束时长，暂不占位也不作无条件保证",
                    }
                )
                events.append(
                    {
                        "task_id": task_id,
                        "title": title,
                        "start": tm.iso_text(event_at),
                        "duration_minutes": duration if duration and duration > 0 else None,
                    }
                )
                continue
            end = event_at + duration
            raw["busy"].append(
                {
                    "id": f"event:{task_id}",
                    "title": title,
                    "start": tm.iso_text(event_at),
                    "end": tm.iso_text(end),
                    "kind": "event",
                    "source_refs": refs,
                }
            )
            events.append(
                {
                    "task_id": task_id,
                    "title": title,
                    "start": tm.iso_text(event_at),
                    "end": tm.iso_text(end),
                    "duration_minutes": duration,
                }
            )
            included_meta[task_id] = summary(task, estimate_minutes=duration, mapped_as="fixed_event")
            continue

        # Confirmed must-do task with a deadline.  Event-linked preparation
        # tasks are estimate-only: they keep *no official deadline*, but their
        # internal arrangement bound is the linked event's start (and, for a
        # materialised daily occurrence, the end of its own anchor day).
        at_text, deadline_abs, precision = _point_description(task.get("deadline"))
        prep_release_at = None
        prep_bound_date_only = False
        prep_bound_failed = False
        if is_prep_task:
            at_text, deadline_abs, precision = None, horizon_end, "prep_estimate"
            prep_bound_date_only = bool(task.get("prep_limit_date_only"))
            prep_bound = _parse_store_time(task.get("prep_limit")) if task.get("prep_limit") else None
            if prep_bound is not None:
                deadline_abs = min(deadline_abs, prep_bound)
            prep_rule = task.get("recurrence") if isinstance(task.get("recurrence"), dict) else {}
            raw_anchor = prep_rule.get("anchor_date") if prep_rule.get("independent") is True else None
            if isinstance(raw_anchor, str):
                try:
                    prep_anchor = date.fromisoformat(raw_anchor)
                except ValueError:
                    prep_anchor = None
                if prep_anchor is not None and prep_anchor >= today + timedelta(days=days):
                    # Each materialised daily occurrence owns its own day.
                    outside_window.append(
                        summary(
                            task,
                            reason="outside_window",
                            deadline=tm.iso_text(horizon_end),
                            message=f"超出本次 {days} 天视窗，不给出完成保证",
                            reasons=["outside_window"],
                        )
                    )
                    continue
            release_text = task.get("prep_release")
            if isinstance(release_text, str) and release_text:
                release_minute = _parse_store_time(release_text)
                if release_minute is not None and release_minute > now:
                    prep_release_at = release_minute
            if deadline_abs <= max(now, prep_release_at or now):
                prep_bound_failed = True
        if prep_bound_failed:
            outside_window.append(
                summary(
                    task,
                    reason="prep_bound_passed",
                    deadline=tm.iso_text(deadline_abs),
                    message="原日程开始前（或该份准备所属日期内）已没有可安排的时间，不纳入本次试算",
                    reasons=["prep_bound_passed"],
                )
            )
            continue
        if deadline_abs is None:
            missing.append(
                {
                    "task_id": task_id,
                    "title": title,
                    "field": "deadline",
                    "reason": "deadline_missing" if precision not in {"date", "day", "date_only"} else "deadline_date_only",
                    "message": "缺少明确截止时间，未擅自假定日末时刻",
                }
            )
            continue
        if deadline_abs > horizon_end:
            outside_window.append(
                summary(
                    task,
                    reason="outside_window",
                    deadline=tm.iso_text(deadline_abs),
                    message=f"超出本次 {days} 天视窗，不给出完成保证",
                    reasons=(
                        ["outside_window", "date_only_deadline"]
                        if precision in {"date", "day", "date_only"}
                        else ["outside_window"]
                    ),
                )
            )
            continue
        if precision in {"date", "day", "date_only"}:
            missing.append(
                {
                    "task_id": task_id,
                    "title": title,
                    "field": "deadline",
                    "reason": "deadline_date_only",
                    "message": "截止只有日期、没有明确时刻；未把日末当作官方截止",
                }
            )
            continue
        if deadline_abs <= now:
            overdue_item = {
                "task_id": task_id,
                "title": title,
                "deadline": tm.iso_text(deadline_abs),
                "reason": "overdue_deadline",
                "message": "已超过原截止时间，需要补填新的个人处理目标",
            }
            overdue.append(overdue_item)
            continue

        plan = task.get("plan") or {}
        plan_at = _parse_store_time(plan.get("at")) if isinstance(plan, dict) else None
        plan_minutes = plan.get("minutes") if isinstance(plan, dict) else None
        if isinstance(plan_minutes, bool) or not isinstance(plan_minutes, int):
            plan_minutes = None
        override = durations.get(task_id)
        estimate = override if override is not None else plan_minutes
        estimate_source = "local_input" if override is not None else "legacy_plan_minutes"
        if is_prep_task and (estimate is None or estimate <= 0):
            prep_template = event_prep.TEMPLATES.get(str(prep_link.get("template_id") or ""))
            if prep_template and prep_template.get("estimated_minutes"):
                estimate = int(prep_template["estimated_minutes"])
                estimate_source = "prep_template"
        if estimate is None or estimate <= 0:
            missing.append(
                {
                    "task_id": task_id,
                    "title": title,
                    "field": "estimate",
                    "reason": "estimate_missing",
                    "message": "没有可用估时（旧计划 minutes=0 视为未知），请补填本次试算用的分钟数",
                    "deadline": tm.iso_text(deadline_abs),
                    "plan_at": tm.iso_text(plan_at) if plan_at is not None else None,
                }
            )
            if plan_at is not None and plan_at >= now and plan_at < horizon_end:
                # Unknown-duration legacy plan: protect its confirmed start
                # conservatively for one grid cell; never count work twice.
                placeholder_end = min(plan_at + GRID_MINUTES, horizon_end)
                if placeholder_end > plan_at:
                    raw["busy"].append(
                        {
                            "id": f"protected-plan:{task_id}",
                            "title": f"原个人计划（时长未知）· {title}",
                            "start": tm.iso_text(plan_at),
                            "end": tm.iso_text(placeholder_end),
                            "kind": "protected_plan",
                            "source_refs": refs,
                        }
                    )
                    protected_plans.append(
                        summary(task, reason="protected_unknown_plan", plan_at=tm.iso_text(plan_at))
                    )
            continue
        if estimate > MAX_CHUNK_MINUTES:
            missing.append(
                {
                    "task_id": task_id,
                    "title": title,
                    "field": "estimate",
                    "reason": "estimate_too_large",
                    "message": f"单项估时超过 M1 单段上限 {MAX_CHUNK_MINUTES} 分钟，请拆分事项后再试算",
                    "deadline": tm.iso_text(deadline_abs),
                }
            )
            continue
        raw_task: dict[str, Any] = {
            "id": task_id,
            "title": title,
            "deadline": tm.iso_text(deadline_abs),
            "chunk_minutes": estimate,
            "chunk_count": 1,
            "release_at": tm.iso_text(prep_release_at) if prep_release_at is not None else None,
            "evidence": evidence,
            "evidence_refs": refs,
        }
        if isinstance(task.get("recurrence"), dict):
            raw_task["recurrence"] = copy.deepcopy(task["recurrence"])
        if plan_at is not None:
            if plan_at < now:
                missing.append(
                    {
                        "task_id": task_id,
                        "title": title,
                        "field": "plan",
                        "reason": "legacy_plan_in_past",
                        "message": "旧个人计划已开始或已过期；M1 不移动既有计划，请先在原任务里调整计划",
                        "deadline": tm.iso_text(deadline_abs),
                        "plan_at": tm.iso_text(plan_at),
                    }
                )
                continue
            fixed_end = plan_at + estimate
            if fixed_end > horizon_end:
                outside_window.append(
                    summary(
                        task,
                        reason="fixed_plan_outside_window",
                        message=f"既有个人计划延伸到 {days} 天视窗外，不作覆盖保证",
                        plan_at=tm.iso_text(plan_at),
                    )
                )
                continue
            raw_task["fixed_start"] = tm.iso_text(plan_at)
            raw_task["fixed_end"] = tm.iso_text(fixed_end)
            raw_task["buffer_applies"] = True
            included_meta[task_id] = summary(
                task,
                estimate_minutes=estimate,
                mapped_as="fixed_personal_plan",
                plan_at=tm.iso_text(plan_at),
                plan_end=tm.iso_text(fixed_end),
            )
        else:
            included_meta[task_id] = summary(
                task,
                estimate_minutes=estimate,
                mapped_as="movable_must_do",
                estimate_source=estimate_source,
            )
        if is_prep_task:
            included_meta[task_id].update(
                mapped_as="prep_fixed_plan" if plan_at is not None else "prep_estimate_only",
                estimate_source=estimate_source,
                deadline_ignored=True,
                arrange_before=tm.iso_text(deadline_abs),
                arrange_before_date_only=prep_bound_date_only,
            )
        raw["tasks"].append(raw_task)

    # M2: virtually expand recurring tasks only inside the horizon.  Dedupe
    # against every formal task occurrence of that series (including done or
    # dismissed instances) so an already-generated next formal instance is
    # never double-counted.  Nothing is written to Store.
    existing_occurrences: set[tuple[str, int]] = set()
    for source_task in all_tasks:
        rule = source_task.get("recurrence")
        if not isinstance(rule, dict):
            continue
        series = str(rule.get("series_id") or source_task.get("id") or "")
        occurrence = _parse_store_time(source_task.get("deadline"))
        if series and occurrence is not None:
            existing_occurrences.add((series, occurrence))
    expanded = expand_recurrences(
        raw,
        now=now,
        days=days,
        existing_occurrences=existing_occurrences,
    )
    raw = expanded["raw"]
    templates = {p["task_id"] for p in protected_plans if p["reason"] == "adopted"}
    raw["tasks"] = [t for t in raw["tasks"] if t["id"] not in templates]
    recurrence_report = expanded["report"]
    by_source_id = {str(item.get("id")): item for item in all_tasks}
    for raw_task in list(raw["tasks"]):
        if not raw_task.get("virtual"):
            continue
        virtual_id = str(raw_task["id"])
        source_id = str(raw_task.get("source_task_id") or "")
        source_task = by_source_id.get(source_id)
        template_meta = dict(included_meta.get(source_id, {}))
        if source_task is not None:
            template_meta.update(
                summary(
                    source_task,
                    estimate_minutes=raw_task.get("chunk_minutes", source_task.get("chunk_minutes")),
                    mapped_as=template_meta.get("mapped_as", "virtual_recurrence"),
                    virtual=True,
                    series_key=raw_task.get("series_key"),
                    source_task_id=source_id,
                    occurrence=tm.iso_text(int(raw_task.get("series_occurrence") or 0)),
                )
            )
            template_meta["deadline"] = raw_task.get("deadline")
        included_meta[virtual_id] = template_meta

    raw["tasks"].sort(key=lambda item: item["id"])
    raw["busy"].sort(key=lambda item: (item["start"], item["id"]))
    revision = _revision(all_tasks, sources, now=now, days=days)
    prep_warnings: list[str] = []
    seen_date_only: set[str] = set()
    for meta in included_meta.values():
        if not meta.get("arrange_before_date_only"):
            continue
        title_key = str(meta.get("title") or meta.get("task_id") or "")
        if title_key in seen_date_only:
            continue
        seen_date_only.add(title_key)
        prep_warnings.append(
            f"提前准备「{title_key}」的原日程只写了日期、没有开始时刻；暂按当天零点前安排，请核对实际开始时间。"
        )
    return {
        "raw": raw,
        "revision": revision,
        "template": template,
        "missing": missing,
        "overdue": overdue,
        "pending_review": pending_review,
        "outside_window": outside_window,
        "snoozed": snoozed,
        "protected_plans": protected_plans,
        "other_gaps": other_gaps,
        "recurring": recurring,
        "events": events,
        "included_meta": included_meta,
        "days": days,
        "now": now,
        "horizon": {
            "start": today.isoformat(),
            "end": (today + timedelta(days=days)).isoformat(),
        },
        "all_tasks": all_tasks,
        "sources": sources,
        "recurrence_report": recurrence_report,
        "warnings": prep_warnings,
    }


def _coverage_from_mapped(mapping: dict[str, Any]) -> dict[str, Any]:
    raw = mapping["raw"]
    missing = mapping["missing"]
    overdue = mapping["overdue"]
    pending = mapping["pending_review"]
    outside = mapping["outside_window"]
    snoozed = mapping["snoozed"]
    protected = mapping["protected_plans"]
    unknown_ids = sorted({str(item["task_id"]) for item in missing})
    overdue_ids = sorted({str(item["task_id"]) for item in overdue})
    outside_ids = sorted({str(item["task_id"]) for item in outside})
    pending_ids = sorted({str(item["task_id"]) for item in pending})
    snoozed_ids = sorted({str(item["task_id"]) for item in snoozed})
    excluded = sorted(set(unknown_ids) | set(overdue_ids) | set(outside_ids) | set(pending_ids) | set(snoozed_ids))
    return {
        "included": len(raw["tasks"]),
        "unknown": len(unknown_ids),
        "overdue": len(overdue_ids),
        "fixed_events": len([item for item in raw["busy"] if item.get("kind") == "event"]),
        "pending_review": len(pending_ids),
        "outside_window": len(outside_ids),
        "excluded": excluded,
        "missing": [dict(item) for item in missing],
        "overdue_items": [dict(item) for item in overdue],
        "pending_review_items": [dict(item) for item in pending],
        "outside_window_items": [dict(item) for item in outside],
        "snoozed_items": [dict(item) for item in snoozed],
        "protected_plans": [dict(item) for item in protected],
        "other_gaps": [dict(item) for item in (mapping.get("other_gaps") or [])],
    }


def _source_health(sources: list[dict[str, Any]]) -> dict[str, Any]:
    successes = [
        str((source.get("state") or {}).get("last_success_at"))
        for source in sources
        if (source.get("state") or {}).get("last_success_at")
    ]
    enabled = [source for source in sources if source.get("enabled")]
    return {
        "last_success_at": max(successes) if successes else None,
        "enabled_sources": len(enabled),
        "error_sources": sum(
            1 for source in enabled if (source.get("state") or {}).get("status") == "error"
        ),
    }


def build_context(
    store: Any,
    *,
    now: int | None = None,
    days: int = 7,
) -> dict[str, Any]:
    if now is None:
        now = int(datetime.now(tm.TZ).timestamp() // 60)
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS:
        raise ValidationError(
            [{"field": "days", "code": "range", "message": f"days 必须在 1–{MAX_DAYS} 之间"}]
        )
    mapping = map_store(store, now=now, days=days)
    coverage = _coverage_from_mapped(mapping)
    raw = mapping["raw"]
    included = []
    for task in raw["tasks"]:
        meta = dict(mapping["included_meta"].get(task["id"], {}))
        deadline_ignored = bool(meta.get("deadline_ignored"))
        meta.update(
            {
                "task_id": task["id"],
                "title": task.get("title", ""),
                "estimate_minutes": task["chunk_minutes"],
                "deadline": None if deadline_ignored else task["deadline"],
                "deadline_iso": None if deadline_ignored else task["deadline"],
                "deadline_ignored": deadline_ignored,
                "planning_horizon_end": task["deadline"] if deadline_ignored else None,
                "arrange_before": meta.get("arrange_before"),
                "arrange_before_date_only": bool(meta.get("arrange_before_date_only")),
                "release_at": task.get("release_at"),
                "fixed_start": task.get("fixed_start"),
                "fixed_end": task.get("fixed_end"),
                "evidence_refs": task.get("evidence_refs", []),
                "virtual": bool(task.get("virtual")),
                "series_key": task.get("series_key"),
                "source_task_id": task.get("source_task_id"),
            }
        )
        included.append(meta)
    health = _source_health(mapping["sources"])
    warnings: list[str] = []
    if coverage["unknown"]:
        warnings.append(f"另有 {coverage['unknown']} 项资料不足未纳入；结论只能按已确认的 {len(raw['tasks'])} 项估算。")
    if coverage["pending_review"]:
        warnings.append(f"另有 {coverage['pending_review']} 项通知待核对，未计入结论。")
    if coverage["outside_window"]:
        bound_passed = any(
            item.get("reason") == "prep_bound_passed"
            for item in coverage.get("outside_window_items", [])
        )
        warnings.append(
            f"另有 {coverage['outside_window']} 项超出 {days} 天视窗"
            + ("或原日程开始前已无空档" if bound_passed else "")
            + "，不作完成保证。"
        )
    recurrence_report = mapping.get("recurrence_report") or {}
    if recurrence_report.get("virtual_created"):
        warnings.append(
            f"已虚拟展开 {recurrence_report['virtual_created']} 个周期实例（只读试算，不生成正式任务）；"
            f"已有正式实例去重跳过 {recurrence_report.get('deduped', 0)} 个。"
        )
    for item in recurrence_report.get("warnings") or []:
        warnings.append(str(item))
    for item in mapping.get("warnings") or []:
        if item not in warnings:
            warnings.append(str(item))
    if any(p["reason"]=="protected_unknown_plan" for p in mapping["protected_plans"]):
        warnings.append("有旧个人计划时长未知，已先按受保护占位保守处理，未重复计入工时。")
    if any(p["reason"]=="adopted" for p in mapping["protected_plans"]):
        warnings.append("已采用的个人计划按原时段保留，不重复排程。")
    if health["error_sources"]:
        warnings.append(f"有 {health['error_sources']} 个启用来源最近同步异常；没有新消息不等于没有新通知。")
    return {
        "ok": True,
        "version": __version__,
        "planner_version": "m2",
        "travel_routing": "direct_then_shortest",
        "now": tm.iso_text(now),
        "time_zone": tm.TIME_ZONE,
        "grid_minutes": GRID_MINUTES,
        "days": days,
        "horizon": mapping["horizon"],
        "input_revision": mapping["revision"],
        "coverage": coverage,
        "included_tasks": included,
        "events": mapping["events"],
        "suggested_available": mapping["template"],
        "suggested_available_is_template": True,
        "availability_note": "默认可用时段只是未确认模板，仅在本次试算中使用，不会写入正式日程。",
        "warnings": warnings,
        "source_health": health,
        "recurring_tasks": mapping["recurring"],
        "recurrence_report": mapping.get("recurrence_report", {}),
        "scope_note": f"七天内仅纳入 open 且已确认的 must_do；完成、忽略、待核对和视窗外事项不会伪装成已排完。",
    }
