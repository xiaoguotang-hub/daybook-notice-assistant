"""Premade preparation tasks for calendar-style events.

An event and the work needed to prepare for it are different things.  This
module turns an open ``event`` into a separate ``must_do`` preparation task
with a clear title, checklist and estimate.  Completing that task therefore
never checks off the original event.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

from .store import SHANGHAI

LINK_PREFIX = "event_prep:"
TEMPLATE_ORDER = ("exam", "tutoring", "meeting", "interview", "outing", "generic")


class PrepError(ValueError):
    """A user-facing preparation error with an HTTP-style status."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


TEMPLATES: dict[str, dict[str, Any]] = {
    "exam": {
        "event_label": "考试",
        "label": "考前复习",
        "estimated_minutes": 180,
        "description": "列出范围、逐块复习，再用一次限时自测查漏补缺。",
        "action": "按清单完成考前复习；可以分成几次完成。",
        "steps": [
            "写下考试范围和重点，圈出最没把握的 2–3 块",
            "按重点逐块复习，做对应例题和习题并整理错题",
            "做一次限时自测，回看错题和易忘点",
        ],
    },
    "tutoring": {
        "event_label": "家教",
        "label": "家教备课",
        "estimated_minutes": 45,
        "description": "先定授课内容，再备例题，最后回看上次的反馈。",
        "action": "把这次授课要讲的内容、例题和练习准备好。",
        "steps": [
            "确认本次授课内容、进度和目标",
            "准备讲义、例题和课后练习",
            "回看上次反馈，确认时间、地点和所需材料",
        ],
    },
    "meeting": {
        "event_label": "开会",
        "label": "会议准备",
        "estimated_minutes": 30,
        "description": "把议题、材料和要问的事提前列清楚。",
        "action": "把会议要讨论的事、材料和问题提前准备好。",
        "steps": [
            "确认会议议题、目标和自己要发言的部分",
            "准备并核对材料、数据或演示内容",
            "列出需要会上确认的问题或决定",
        ],
    },
    "interview": {
        "event_label": "面试",
        "label": "面试准备",
        "estimated_minutes": 60,
        "description": "查背景、备例子、想好反问，带上需要的东西。",
        "action": "把面试要用到的背景、例子和问题准备好。",
        "steps": [
            "查清单位、岗位和面试形式",
            "准备自我介绍和 2–3 个具体事例",
            "整理要反问的问题、携带材料和路线时间",
        ],
    },
    "outing": {
        "event_label": "出行",
        "label": "出行准备",
        "estimated_minutes": 30,
        "description": "核对路线、证件和随身物品，别到出发才发现漏了。",
        "action": "把出发前要确认和携带的东西准备好。",
        "steps": [
            "确认出发时间、集合地点和路线",
            "核对证件、票务、预约和住宿",
            "准备随身物品，查看天气和应急方案",
        ],
    },
    "generic": {
        "event_label": "通用",
        "label": "准备清单",
        "estimated_minutes": 30,
        "description": "把推进这件事需要准备的东西写清楚、逐项确认。",
        "action": "列好准备清单，逐项确认需要的东西。",
        "steps": [
            "写下这次日程要达成的结果",
            "列出必须带的材料、要联系的人和待确认信息",
            "提前留出准备时间并检查一遍",
        ],
    },
}

_CLASSIFIERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("exam", re.compile(r"考试|考前|期末考|期中考|模拟考|补考|统考|机考|笔试|测验|测评|quiz|exam", re.I)),
    ("interview", re.compile(r"面试|面签|复试|答辩")),
    ("meeting", re.compile(
        r"开会|会议|例会|班会|团会|学代会|研代会|代表大会|座谈会|讨论会|评审会|"
        r"培训会|宣讲会|报告会|分享会|讲座|大会"
    )),
    ("tutoring", re.compile(r"家教|辅导|补课|试讲|授课|讲课|上课")),
    ("outing", re.compile(r"出行|出发|旅行|旅游|返校|返乡|出差|航班|机场|高铁|车站")),
)


def _display_status(task: dict[str, Any]) -> str:
    """The same open/reviewed display-state rules used by the dashboard."""
    if task.get("user_status") != "open":
        return str(task.get("user_status") or "")
    if task.get("ai_status") == "needs_review" and task.get("review_confirmed"):
        if (task.get("deadline") or {}).get("at"):
            return "must_do"
        if (task.get("event_start") or {}).get("at"):
            return "event"
    return str(task.get("ai_status") or "")


def _parse_dt(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(SHANGHAI) if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI)


def public_template(template_id: str) -> dict[str, Any]:
    """Return the browser-facing template fields (without classifier details)."""
    template = TEMPLATES[template_id]
    return {
        "id": template_id,
        "event_label": template["event_label"],
        "label": template["label"],
        "estimated_minutes": template["estimated_minutes"],
        "description": template["description"],
        "steps": list(template["steps"]),
    }


def public_templates() -> list[dict[str, Any]]:
    return [public_template(template_id) for template_id in TEMPLATE_ORDER]


def detect_template(task: dict[str, Any]) -> str:
    """Pick a preset from the event title/action/steps; fall back to generic."""
    steps = task.get("steps")
    pieces = [
        str(task.get("title") or ""),
        str(task.get("action") or ""),
        *([str(step) for step in steps] if isinstance(steps, list) else []),
    ]
    text = " ".join(pieces)
    for template_id, pattern in _CLASSIFIERS:
        if pattern.search(text):
            return template_id
    return "generic"


def load_links(store: Any) -> dict[str, dict[str, Any]]:
    """Read only the event→prep links; corrupt rows are ignored, never fatal."""
    with store._lock:
        rows = store.conn.execute(
            "SELECT key,value FROM app_meta WHERE key GLOB 'event_prep:*'"
        ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        key, value = row[0], row[1]
        event_id = str(key)[len(LINK_PREFIX):]
        if not event_id:
            continue
        try:
            record = json.loads(value)
        except (TypeError, ValueError):
            continue
        if not isinstance(record, dict) or not isinstance(record.get("task_id"), str):
            continue
        if record.get("template_id") not in TEMPLATES:
            continue
        result[event_id] = record
    return result


def link_task_ids(link: dict[str, Any]) -> list[str]:
    """All task ids belonging to a link (old links only have ``task_id``)."""
    ids: list[str] = []
    for value in [link.get("task_id"), *(link.get("task_ids") or [])]:
        if isinstance(value, str) and value and value not in ids:
            ids.append(value)
    return ids


def is_prep_task(store: Any, task_id: str) -> bool:
    """True when this task is the current occurrence of an event-preparation link."""
    return any(task_id in link_task_ids(link) for link in load_links(store).values())


def open_prep_summary(store: Any, event_id: str) -> dict[str, Any] | None:
    """Describe still-open linked preparation tasks for an event (read-only).

    Used before dismissing/cancelling an event: the UI must ask what to do
    with the preparation instead of silently orphaning or deleting it.
    Progress (plan, adopted segments, work/study minutes) is only summarised;
    nothing here writes.
    """
    try:
        link = load_links(store).get(event_id)
    except Exception:
        return None
    if not link:
        return None
    by_id = {
        str(task.get("id")): task
        for task in store.list_tasks()
        if isinstance(task, dict)
    }
    opened = [
        by_id[tid]
        for tid in link_task_ids(link)
        if tid in by_id and by_id[tid].get("user_status") == "open"
    ]
    if not opened:
        return None
    planned: list[str] = []
    done_minutes = 0
    total_minutes = 0
    for task in opened:
        plan = task.get("plan") or {}
        work = plan.get("work") or {}
        study = plan.get("study") or {}
        if work:
            done_minutes += int(work.get("done") or 0)
            total_minutes += int(work.get("total") or 0)
        elif study.get("scheduled"):
            done_minutes += int(study.get("done") or 0)
            total_minutes += int(plan.get("minutes") or 0)
        if plan.get("at") or plan.get("segments"):
            planned.append(str(task.get("id")))
    return {
        "event_id": event_id,
        "task_id": opened[0]["id"],
        "task_ids": [task["id"] for task in opened],
        "titles": [str(task.get("title") or task["id"]) for task in opened][:3],
        "title": str(opened[0].get("title") or opened[0]["id"]),
        "count": len(opened),
        "planned_count": len(planned),
        "planned_task_ids": planned,
        "done_minutes": done_minutes,
        "total_minutes": total_minutes,
        "has_progress": bool(done_minutes) or bool(planned),
    }


def decorate_tasks(store: Any, tasks: list[dict[str, Any]], now: datetime | None = None) -> None:
    """Attach read-only UI metadata to serialized tasks (never writes)."""
    now = now or datetime.now(SHANGHAI)
    by_id = {task.get("id"): task for task in tasks}
    for event_id, link in load_links(store).items():
        event = by_id.get(event_id)
        occurrences = [by_id[tid] for tid in link_task_ids(link) if tid in by_id]
        if not event or not occurrences:
            continue
        template_id = str(link["template_id"])
        template = TEMPLATES[template_id]
        # All daily occurrences stay attached to the same event through
        # prep_for; the event card links to the earliest still-open one.
        for occurrence in occurrences:
            occurrence["prep_for"] = {
                "event_id": event_id,
                "title": event["title"],
                "template_id": template_id,
                "event_label": template["event_label"],
                "label": template["label"],
                "estimated_minutes": template["estimated_minutes"],
            }
        prep = min(
            occurrences,
            key=lambda item: (
                item.get("user_status") != "open",
                str((item.get("recurrence") or {}).get("anchor_date") or "9999"),
                str(item.get("id")),
            ),
        )
        event["prep_link"] = {
            "task_id": prep["id"],
            "template_id": template_id,
            "event_label": template["event_label"],
            "label": template["label"],
            "task_title": prep["title"],
            "user_status": prep["user_status"],
            "estimated_minutes": template["estimated_minutes"],
            "occurrence_count": len(occurrences),
        }
    for task in tasks:
        if (
            task.get("user_status") == "open"
            and task.get("display_status") == "event"
            and _parse_dt((task.get("event_start") or {}).get("at")) is not None
            and _parse_dt((task.get("event_start") or {}).get("at")) > now
        ):
            task["prep_suggestion"] = public_template(detect_template(task))


def _new_task_id(store: Any, event_id: str) -> str:
    base = "prep_" + event_id
    if store.get_task(base) is None:
        return base
    candidate = base[:72].rstrip("_-") + "_" + hashlib.sha256(event_id.encode("utf-8")).hexdigest()[:10]
    suffix = 2
    while store.get_task(candidate) is not None:
        candidate = base[:60].rstrip("_-") + "_" + hashlib.sha256(
            f"{event_id}:{suffix}".encode("utf-8")
        ).hexdigest()[:10]
        suffix += 1
    return candidate


def _due_point(event: dict[str, Any]) -> dict[str, Any]:
    starts = _parse_dt((event.get("event_start") or {}).get("at"))
    source = event.get("event_start") or {}
    deadline = event.get("deadline") or {}
    if deadline.get("at"):
        when = _parse_dt(deadline["at"])
        if when is not None and starts is not None and when < starts:
            source = deadline
    due = dict(source)
    due["raw"] = f"提前准备：{event.get('title') or '日程'}"
    due["manual"] = True
    return due


def clear_prep_deadlines(store: Any) -> list[str]:
    """Remove legacy deadlines from prep tasks (they are estimate-only now).

    Older 0.16 builds copied an event/date-only deadline onto the generated
    prep task.  Preparation work no longer has an official deadline: the
    planner uses its template estimate and schedules it within the available
    window.  Keep the original event untouched and return the task ids that
    changed so startup can log the migration.
    """
    removed: list[str] = []
    with store._write_scope():
        for link in load_links(store).values():
            for task_id in link_task_ids(link):
                task = store.get_task(task_id)
                if not task or not task.get("deadline"):
                    continue
                store.conn.execute(
                    "UPDATE tasks SET deadline_json=NULL, deadline_at=NULL WHERE id=?",
                    (task_id,),
                )
                removed.append(task_id)
    return removed


def create_prep(
    store: Any,
    event_id: str,
    template_id: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Create (or return) the linked preparation task for an event.

    The task, its creation event and the link are one SQLite transaction.
    Calling this again for the same event returns the original task.
    """
    now = now or datetime.now(SHANGHAI)
    if not isinstance(event_id, str) or not event_id:
        raise PrepError("日程不存在", 404)
    if template_id not in (None, ""):
        if not isinstance(template_id, str) or template_id not in TEMPLATES:
            raise PrepError("不支持的准备类型", 400)
    with store._write_scope():
        event = store.get_task(event_id)
        if not event:
            raise PrepError("日程不存在", 404)
        links = load_links(store)
        link = links.get(event_id)
        if link:
            existing = store.get_task(link["task_id"])
            if existing:
                if existing.get("cleared_at"):
                    raise PrepError("该准备事项已清理，请刷新后查看当前安排", 409)
                template = TEMPLATES[link["template_id"]]
                return {
                    "ok": True,
                    "created": False,
                    "task_id": existing["id"],
                    "task_title": existing["title"],
                    "template_id": link["template_id"],
                    "event_label": template["event_label"],
                    "label": template["label"],
                }
            # A previously linked task is gone; clear the orphan and offer a new one.
            store.conn.execute("DELETE FROM app_meta WHERE key=?", (LINK_PREFIX + event_id,))

        if event.get("user_status") != "open" or _display_status(event) != "event":
            raise PrepError("只有未完成的日程可以使用提前准备", 409)
        start = (event.get("event_start") or {}).get("at")
        start_dt = _parse_dt(start)
        if start_dt is None:
            raise PrepError("这个日程没有可做准备的时间", 409)
        if start_dt <= now:
            raise PrepError("日程已开始，不能再提前准备", 409)

        selected = str(template_id or detect_template(event))
        template = TEMPLATES[selected]
        stamp = now.isoformat(timespec="seconds")
        task_id = _new_task_id(store, event_id)
        title = f"{event.get('title') or '日程'} · {template['label']}"
        if len(title) > 120:
            title = title[:117] + "…"
        task = {
            "id": task_id,
            "ai_status": "must_do",
            "ai_category": "must_do",
            "title": title,
            "action": template["action"],
            "steps": list(template["steps"]),
            # Preparation is estimate-only: it deliberately has no official
            # deadline.  The event keeps its own date; completing the prep
            # never completes the event.
            "deadline": None,
            "event_start": None,
            "relevance_reason": (
                f"由日程「{event.get('title') or '日程'}」的{template['event_label']}类模板生成；"
                "这是独立任务，完成它不会结束原日程。"
            ),
            "confidence": 1.0,
            "review_flags": [],
            "uncertainties": ["由提前准备模板自动生成，可点「编辑」调整。"],
            "evidence": [],
            "recurrence": None,
            "user_status": "open",
            "review_confirmed": False,
        }
        created, updated = store._upsert_tasks_tx([task], stamp)
        if created != 1 or updated:
            raise PrepError("准备任务未创建，请重试", 409)
        record = {
            "task_id": task_id,
            "template_id": selected,
            "created_at": stamp,
        }
        store.conn.execute(
            "INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
            (LINK_PREFIX + event_id, json.dumps(record, ensure_ascii=False)),
        )
        return {
            "ok": True,
            "created": True,
            "task_id": task_id,
            "task_title": title,
            "template_id": selected,
            "event_label": template["event_label"],
            "label": template["label"],
        }
