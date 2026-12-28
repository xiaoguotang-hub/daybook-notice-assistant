"""Manual personal entries parsed from natural language.

The user's text is treated as their own note (no group-relevance filter).  It
is fed to the same JSON task schema used for chat extraction and passes the
same local time/evidence validation.  When the model is unavailable or cannot
produce a usable item, the original text is still kept as a needs-review task.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from notice_parser.models import Evidence, NormalizedMessage, TaskOut
from notice_parser.tasks import AIPayloadError, RawDraft, assemble_tasks, parse_ai_payload
from .recurrence import normalize_recurrence, with_series

MANUAL_PROMPT_VERSION = "notice-manual/0.1/2026-12-24"
MAX_MANUAL_TEXT = 2000
WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

MANUAL_SYSTEM_PROMPT = """你是“个人事务手动录入助手”。用户把只属于自己的事情用自然语言输入，请把它整理成待办/日程。

【输入】
输入是 json：text 是用户原文；now 是当前北京时间；weekday 是今天星期几；message_id 是原文的编号。

【任务与分类】
- 这是用户本人主动录入，全部与用户相关；relevance_reason 一律写“用户手动录入”。
- 一段 text 中可能有多个相互独立的事项，请拆成多个 item；同一事项只输出一次。
- category="event"：有明确开始时间、主要是去参加或到场的活动/日程。
- category="must_do"：有截止时间，或用户明确要做、需要完成的行动。
- category="maybe"：没写明确时间、或时间/内容仍不确定的个人待办。
- 原文没有写时间时：deadline 和 event_start 都为 null，category 用 "maybe"；不要编造时间。
- 只有“尽快/有空/回头”等模糊说法也不得编具体日期。

【时间】
- 一律按 now 的北京时间（UTC+8）换算相对日期（明天、后天、下周三、月底、下个月等）。
- deadline 对应“X前/截止/X之前要交”；event_start 对应“X点集合/开会/参加/出发”。同一个事项可以同时有两个时间点。
- raw 必须原样摘抄原文中的时间短语；local 是带 +08:00 的 ISO 8601，precision 用 "datetime" 或 "date"。
- 原文只有日期没有时刻时：local 用当天 23:59:59，precision="date"，uncertainties 写“原文只写日期，按当日结束处理”。
- 有时刻时 precision="datetime"；无法确定时 local=null、precision="unknown"，并列入 uncertainties。
- 没写年份时选不早于当前日期的最接近年份；不要臆测校历/节假日。

【内容】
- title：2–20 字的简短事项名，不带截止日期。
- action：简短说明要做什么；steps：只列原文明确写到的步骤，没有就返回 []。
- confidence：你对该事项时间与内容的把握，0 到 1。
- evidence：至少一条 {"message_id": message_id, "quote": 原文连续片段}；quote 必须能在 text 中逐字找到（可以只摘录关键部分）。不确定的地方写进 uncertainties。

【重复事项】
- 如果原文明确说“每周三 20:00 值班”“每月 15 号交材料”“每天…”等重复规律，要同时填 recurrence，并把 deadline 或 event_start 设为从 now 开始的下一次发生时间（日期必须与 recurrence 对得上）。
- recurrence 用 {"freq":"weekly","weekday":3,"time":"20:00","precision":"datetime","raw":"每周三 20:00"}；weekday 用 1=周一 … 7=周日。monthly 用 {"freq":"monthly","day":15,"time":null,"precision":"date","raw":"每月15号"}。daily 只需 freq/time。没有时刻时 time 写 null、precision 写 "date"。
- 只支持 daily、weekly、monthly 的单个规则；没有明确重复就填 null，绝不要自己臆造重复。
- 重复事项只放一个主要时间：event → event_start，must_do → deadline，不要同时写两个。

【输出】
只输出一个合法 json 对象，不要 markdown 或解释：
{
  "items": [
    {
      "category": "must_do",
      "title": "交实验报告",
      "action": "把实验报告发给老师",
      "steps": [],
      "deadline": {"raw": "周五下午5点前", "local": "2026-12-25T17:00:00+08:00", "precision": "datetime"},
      "event_start": null,
      "recurrence": null,
      "relevance_reason": "用户手动录入",
      "confidence": 0.95,
      "evidence": [{"message_id": "manual_x", "quote": "周五下午5点前交实验报告"}],
      "uncertainties": []
    }
  ]
}
没有可整理的事项时返回 {"items": []}。
"""


@dataclass
class ManualParseResult:
    tasks: list[TaskOut]
    usage: dict[str, int]
    warnings: list[str]
    fallback: bool = False


def _usage(completion: Any) -> dict[str, int]:
    keys = ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "total_tokens")
    return {k: int(getattr(completion, k, 0) or 0) for k in keys}


def _message(text: str, now: datetime) -> NormalizedMessage:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return NormalizedMessage(
        id=f"manual_{digest}",
        source="manual",
        account_id="manual",
        conversation_id="manual",
        conversation_type="direct",
        conversation_name="手动录入",
        sender_name="我",
        is_self=True,
        ts=now.timestamp(),
        ts_iso=now.isoformat(timespec="seconds"),
        content=text,
        msg_type="manual",
    )


def _fallback(text: str, msg: NormalizedMessage, warning: str) -> ManualParseResult:
    title = " ".join(text.split()).strip()[:20] or "手动录入事项"
    payload = {"items": [{
        "category": "maybe",
        "title": title,
        "action": text,
        "steps": [],
        "deadline": None,
        "event_start": None,
        "relevance_reason": "用户手动录入",
        "confidence": 0.3,
        "evidence": [{"message_id": msg.id, "quote": text}],
        "uncertainties": [warning, "可在页面点「编辑」补充时间"],
    }]}
    items, _ = parse_ai_payload(json.dumps(payload, ensure_ascii=False))
    tasks = assemble_tasks(
        [RawDraft(item=item, allowed_ids=frozenset({msg.id}), batch_ids=("manual",)) for item in items],
        {msg.id: msg},
    )
    return ManualParseResult(tasks=tasks, usage={}, warnings=[warning], fallback=True)


def parse_manual_text(text: str, *, now: datetime, extractor: Any) -> ManualParseResult:
    """Turn one free-form personal note into validated TaskOut item(s)."""

    message = _message(text, now)
    payload = {
        "now": now.isoformat(timespec="seconds"),
        "weekday": WEEKDAYS[now.weekday()],
        "text": text,
        "message_id": message.id,
    }
    user_prompt = (
        "请把下面用户手动输入的内容整理为个人待办，只返回 json 对象：\n"
        + json.dumps(payload, ensure_ascii=False)
    )
    try:
        completion = extractor.complete(MANUAL_SYSTEM_PROMPT, user_prompt)
    except Exception as exc:  # includes missing/invalid API key; keep the note
        return _fallback(text, message, f"AI 识别暂不可用（{type(exc).__name__}），已按原文保存为待确认")
    usage = _usage(completion)
    content = getattr(completion, "content", None)
    if not isinstance(content, str) or not content.strip():
        return _fallback(text, message, "AI 返回为空，已按原文保存为待确认")
    try:
        items, issues = parse_ai_payload(content)
    except AIPayloadError:
        result = _fallback(text, message, "AI 返回内容无法解析，已按原文保存为待确认")
        result.usage = usage
        return result
    if not items:
        result = _fallback(text, message, "AI 未识别到具体事项，已按原文保存为待确认")
        result.usage = usage
        return result
    warnings: list[str] = []
    drafts: list[RawDraft] = []
    for item in items:
        rule = normalize_recurrence(item.recurrence)
        if item.recurrence is not None and rule is None:
            warnings.append("重复规律不够明确，已按单次事项保存")
        item = replace(item, recurrence=rule)
        if not item.evidence:
            item = replace(item, evidence=[Evidence(message.id, text)])
        if not item.relevance_reason:
            item = replace(item, relevance_reason="用户手动录入")
        uncertainties = list(item.uncertainties)
        if item.deadline is None and item.event_start is None:
            uncertainties.append("未识别到明确时间，可在页面点「编辑」补充")
        item = replace(item, evidence=[Evidence(message.id, text)], uncertainties=uncertainties)
        drafts.append(RawDraft(item=item, allowed_ids=frozenset({message.id}), batch_ids=("manual",)))
    tasks = assemble_tasks(drafts, {message.id: message})
    for task in tasks:
        if not task.recurrence:
            continue
        if not (task.deadline and task.deadline.at) and not (task.event_start and task.event_start.at):
            task.recurrence = None
            warnings.append("重复事项缺少下一次时间，已按单次事项保存")
            continue
        task.recurrence = with_series(task.recurrence, task.id)
    warnings.extend(issues)
    return ManualParseResult(tasks=tasks, usage=usage, warnings=warnings)
