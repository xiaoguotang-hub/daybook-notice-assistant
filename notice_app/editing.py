"""Natural-language edits for time and recurrence on an existing task."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .manual import WEEKDAYS
from .recurrence import SH, normalize_recurrence

MAX_EDIT_TEXT = 600

EDIT_SYSTEM_PROMPT = """你是“待办时间与重复规则修改助手”。用户会对一个已有事项用自然语言提出修改。只返回需要变化的字段。

输入是 json：now 是当前北京时间，weekday 是星期几，instruction 是用户的要求，task 是当前事项（title、category、deadline、event_start、recurrence）。

【规则】
- 只能返回 deadline、event_start、recurrence 三个键中确实要改的那些；不需要改的键不要出现。要取消重复时返回 "recurrence": null。
- 改时间时按原事项类型：一般都是截止待办（有 deadline 或 category=must_do）就改 deadline；日程（有 event_start 或 category=event）就改 event_start；两者都有时按用户语义判断。不要无故改变另一个时间。
- “改到周五下午”这类相对日期以 now 为锚点换算成具体日期。原文只有日期没有时刻时 precision="date"、local=当天23:59:59+08:00，raw 写用户原话的时间短语；有明确时刻用 precision="datetime"。
- 不清楚/模糊则不要编日期，直接返回 {"error": "简短原因"}。
- 如果用户要求重复（如“每周三20:00”“每月15号”“每天…”），返回 recurrence，并把对应的时间点设成从 now 开始下一次发生时间。weekday 用 1=周一 … 7=周日；每月用 day=1..31；没有时刻 time=null、precision="date"。recurrence 格式：
  {"freq":"weekly","weekday":3,"time":"20:00","precision":"datetime","raw":"每周三20:00"}
  或 {"freq":"monthly","day":15,"time":null,"precision":"date","raw":"每月15号"}
- 用户说“不重复/取消重复/别重复了”时只返回 {"recurrence": null}。
- 即使原任务已重复，单纯说“改到周五下午”时只返回对应时间点，不要私自改 recurrence。
- 不要修改标题、动作、步骤（这些由表单直接编辑）。只返回 json，不要解释或 markdown。

示例输出：
{"deadline":{"raw":"周五下午","local":"2026-12-25T23:59:59+08:00","precision":"date"}}
或 {"event_start":{"raw":"明天上午9点","local":"2026-12-25T09:00:00+08:00","precision":"datetime"},"recurrence":{"freq":"daily","time":"09:00","precision":"datetime","raw":"每天上午9点"}}
"""


class EditInterpretationError(ValueError):
    pass


@dataclass
class EditInterpretation:
    patch: dict[str, Any]
    usage: dict[str, int]


def _usage(completion: Any) -> dict[str, int]:
    keys = ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "total_tokens")
    return {k: int(getattr(completion, k, 0) or 0) for k in keys}


def _timepoint(value: Any, instruction: str) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise EditInterpretationError("时间格式不正确")
    local = value.get("local")
    if not isinstance(local, str) or not local.strip():
        raise EditInterpretationError("没有识别到明确的新时间，请换个说法（例如：改到周五下午5点前）")
    try:
        dt = datetime.fromisoformat(local.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise EditInterpretationError("AI 返回的时间格式不正确") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SH)
    dt = dt.astimezone(SH)
    precision = str(value.get("precision") or "datetime").strip().lower()
    if precision not in {"datetime", "date"}:
        precision = "datetime"
    if precision == "date":
        dt = dt.replace(hour=23, minute=59, second=59, microsecond=0)
    raw = str(value.get("raw") or "").strip() or instruction.strip()
    return {
        "raw": raw[:200],
        "at": dt.isoformat(timespec="seconds"),
        "precision": precision,
        "manual": True,
    }


def parse_time_instruction(
    task: dict[str, Any], instruction: str, *, now: datetime, extractor: Any
) -> EditInterpretation:
    """Interpret an edit phrase into a validated partial patch."""

    instruction = instruction.strip()
    if not instruction:
        return EditInterpretation(patch={}, usage={})
    payload = {
        "now": now.isoformat(timespec="seconds"),
        "weekday": WEEKDAYS[now.weekday()],
        "instruction": instruction,
        "task": {
            "title": task.get("title") or "",
            "category": task.get("ai_category"),
            "deadline": task.get("deadline"),
            "event_start": task.get("event_start"),
            "recurrence": task.get("recurrence"),
        },
    }
    user_prompt = (
        "请根据下面的 json 数据修改时间和重复规则，只返回 json 对象：\n"
        + json.dumps(payload, ensure_ascii=False)
    )
    try:
        completion = extractor.complete(EDIT_SYSTEM_PROMPT, user_prompt)
    except Exception as exc:  # network/auth — don't pretend the time changed
        raise EditInterpretationError(f"AI 暂不可用（{type(exc).__name__}），请稍后再试") from exc
    usage = _usage(completion)
    content = getattr(completion, "content", None)
    if not isinstance(content, str) or not content.strip():
        raise EditInterpretationError("AI 返回为空，请换个说法再试")
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise EditInterpretationError("AI 返回内容无法解析，请换个说法再试") from exc
    if not isinstance(data, dict):
        raise EditInterpretationError("AI 返回内容无法解析，请换个说法再试")
    if data.get("error"):
        raise EditInterpretationError(str(data["error"])[:300] or "没能理解这句修改，请写得更具体")
    patch: dict[str, Any] = {}
    if "deadline" in data:
        patch["deadline"] = _timepoint(data.get("deadline"), instruction)
    if "event_start" in data:
        patch["event_start"] = _timepoint(data.get("event_start"), instruction)
    if "recurrence" in data:
        raw_rule = data.get("recurrence")
        if raw_rule is None:
            patch["recurrence"] = None
        else:
            rule = normalize_recurrence(raw_rule)
            if rule is None:
                raise EditInterpretationError("重复规律不够明确，请写成“每周三20:00”或“每月15号”")
            patch["recurrence"] = rule
    if not patch:
        raise EditInterpretationError("没有识别到要修改的时间或重复规则，请换个说法")
    return EditInterpretation(patch=patch, usage=usage)
