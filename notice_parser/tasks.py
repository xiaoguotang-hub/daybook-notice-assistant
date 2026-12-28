"""Deduplicate raw AI items and turn them into grounded, reviewable tasks."""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any, Iterable

from .models import (
    Evidence,
    EvidenceOut,
    NormalizedMessage,
    RawItem,
    TaskOut,
    TimePoint,
    TimePointOut,
)


SHANGHAI = timezone(timedelta(hours=8), name="Asia/Shanghai")
LOW_CONFIDENCE = 0.70


class AIPayloadError(ValueError):
    """The model response could not be parsed into the expected top-level shape."""


def normalize_for_match(text: str) -> str:
    """Normalise only for substring checks; display always uses the original text."""

    value = unicodedata.normalize("NFKC", text or "")
    value = value.replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    value = value.replace("\ufeff", "")
    value = re.sub(r"\s+", "", value)
    return value.casefold()


def _unique(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        cleaned = str(value).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _time_dt(value: str | None) -> datetime | None:
    if not value or not str(value).strip():
        return None
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(SHANGHAI)


def _time_key(tp: TimePoint | None) -> str:
    if tp is None:
        return ""
    dt = _time_dt(tp.local)
    if dt is not None:
        return dt.isoformat()
    raw = normalize_for_match(tp.raw or "")
    return f"raw:{raw}" if raw else ""


def _title_key(title: str) -> str:
    return normalize_for_match(title)


def _require_string(entry: dict[str, Any], key: str, *, allow_empty: bool = True) -> str:
    if key not in entry:
        raise ValueError(f"{key}: 缺少该字段")
    value = entry[key]
    if not isinstance(value, str):
        raise ValueError(f"{key}: 必须是字符串")
    if not allow_empty and not value.strip():
        raise ValueError(f"{key}: 不能为空")
    return value


def _optional_string(entry: dict[str, Any], key: str, default: str = "") -> str:
    value = entry.get(key, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{key}: 必须是字符串")
    return value


def _string_list(entry: dict[str, Any], key: str) -> list[str]:
    value = entry.get(key, [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{key}: 必须是字符串数组")
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValueError(f"{key}[{index}]: 必须是字符串")
    return list(value)


def _parse_timepoint(value: Any, key: str) -> TimePoint | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{key}: 必须是对象或 null")
    raw = value.get("raw", "")
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise ValueError(f"{key}.raw: 必须是字符串")
    local = value.get("local")
    if local is not None and not isinstance(local, str):
        raise ValueError(f"{key}.local: 必须是字符串或 null")
    precision = value.get("precision", "unknown")
    if precision is None:
        precision = "unknown"
    if not isinstance(precision, str):
        raise ValueError(f"{key}.precision: 必须是字符串")
    return TimePoint(raw=raw, local=local, precision=precision)


def _parse_evidence_list(entry: dict[str, Any]) -> list[Evidence]:
    value = entry.get("evidence", [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("evidence: 必须是数组")
    result: list[Evidence] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise ValueError(f"evidence[{index}]: 必须是对象")
        message_id = raw.get("message_id")
        quote = raw.get("quote")
        if not isinstance(message_id, str):
            raise ValueError(f"evidence[{index}].message_id: 必须是字符串")
        if not isinstance(quote, str):
            raise ValueError(f"evidence[{index}].quote: 必须是字符串")
        result.append(Evidence(message_id=message_id, quote=quote))
    return result


def _parse_raw_item(entry: Any) -> RawItem:
    if not isinstance(entry, dict):
        raise ValueError("item 必须是对象")
    category = entry.get("category")
    if not isinstance(category, str) or category not in {"must_do", "event", "maybe"}:
        raise ValueError("category: 必须是 must_do、event 或 maybe")
    title = _require_string(entry, "title")
    action = _optional_string(entry, "action")
    relevance_reason = _optional_string(entry, "relevance_reason")
    confidence_raw = entry.get("confidence", 0.0)
    if confidence_raw is None:
        confidence = 0.0
    elif isinstance(confidence_raw, bool) or not isinstance(confidence_raw, (int, float)):
        raise ValueError("confidence: 必须是数字")
    else:
        confidence = float(confidence_raw)
    return RawItem(
        category=category,  # type: ignore[arg-type]
        title=title,
        action=action,
        steps=_string_list(entry, "steps"),
        deadline=_parse_timepoint(entry.get("deadline"), "deadline"),
        event_start=_parse_timepoint(entry.get("event_start"), "event_start"),
        relevance_reason=relevance_reason,
        confidence=confidence,
        evidence=_parse_evidence_list(entry),
        uncertainties=_string_list(entry, "uncertainties"),
        recurrence=entry.get("recurrence") if isinstance(entry.get("recurrence"), dict) else None,
    )


def parse_ai_payload(text: str) -> tuple[list[RawItem], list[str]]:
    """Parse JSON and validate items one by one; never drop an invalid item silently."""

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AIPayloadError(f"模型输出不是合法 JSON：{exc.msg}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise AIPayloadError("模型输出缺少 items 数组")
    items: list[RawItem] = []
    issues: list[str] = []
    for index, entry in enumerate(payload["items"]):
        try:
            items.append(_parse_raw_item(entry))
        except (ValueError, OverflowError) as exc:
            issues.append(f"item[{index}] 字段不合规（{exc or 'validation error'}）")
    return items, issues


@dataclass
class RawDraft:
    item: RawItem
    allowed_ids: frozenset[str]
    batch_ids: tuple[str, ...] = ()
    merged: bool = False


def _evidence_key(evidence: Evidence) -> tuple[str, str]:
    return evidence.message_id, normalize_for_match(evidence.quote)


def _combine_evidence(first: list[Evidence], second: list[Evidence]) -> list[Evidence]:
    seen: set[tuple[str, str]] = set()
    result: list[Evidence] = []
    for entry in [*first, *second]:
        key = _evidence_key(entry)
        if key not in seen:
            seen.add(key)
            result.append(entry)
    return result


def _same_event(a: RawItem, b: RawItem) -> bool:
    if _time_key(a.deadline) != _time_key(b.deadline):
        return False
    if _time_key(a.event_start) != _time_key(b.event_start):
        return False
    title_a, title_b = _title_key(a.title), _title_key(b.title)
    if not title_a or not title_b:
        return False
    categories_compatible = a.category == b.category or "maybe" in {a.category, b.category}
    if title_a == title_b:
        return categories_compatible
    if not categories_compatible:
        return False
    ratio = SequenceMatcher(None, title_a, title_b, autojunk=False).ratio()
    if ratio < 0.86:
        return False
    has_any_time = bool(_time_key(a.deadline) or _time_key(a.event_start))
    evidence_ids_a = {e.message_id for e in a.evidence}
    evidence_ids_b = {e.message_id for e in b.evidence}
    return has_any_time or bool(evidence_ids_a & evidence_ids_b)


def merge_drafts(drafts: list[RawDraft]) -> list[RawDraft]:
    """Merge duplicate tasks (overlapping batch tails and cross-posted notices).

    The merge is intentionally conservative: same resolved times and either an
    identical title or a high title-similarity ratio. Different deadlines remain
    separate tasks. ``maybe`` and a definite category for the same item are
    merged and downgraded to ``maybe``.
    """

    merged: list[RawDraft] = []
    for draft in drafts:
        match_index: int | None = None
        for index, existing in enumerate(merged):
            if _same_event(existing.item, draft.item):
                match_index = index
                break
        if match_index is None:
            merged.append(draft)
            continue

        old = merged[match_index]
        a, b = old.item, draft.item
        representative = a if a.confidence >= b.confidence else b
        category = a.category if a.category == b.category else "maybe"
        uncertainties = _unique([*a.uncertainties, *b.uncertainties])
        if a.category != b.category:
            uncertainties.append("模型对事项类别判断不一致，已降为待确认")

        combined_item = RawItem(
            category=category,
            title=representative.title or a.title or b.title,
            action=representative.action or a.action or b.action,
            steps=_unique([*representative.steps, *(a.steps if representative is b else b.steps)]),
            deadline=representative.deadline or a.deadline or b.deadline,
            event_start=representative.event_start or a.event_start or b.event_start,
            relevance_reason=representative.relevance_reason
            or a.relevance_reason
            or b.relevance_reason,
            confidence=max(a.confidence, b.confidence),
            evidence=_combine_evidence(a.evidence, b.evidence),
            uncertainties=_unique(uncertainties),
            recurrence=representative.recurrence or a.recurrence or b.recurrence,
        )
        merged[match_index] = RawDraft(
            item=combined_item,
            allowed_ids=old.allowed_ids | draft.allowed_ids,
            batch_ids=tuple(dict.fromkeys([*old.batch_ids, *draft.batch_ids])),
            merged=True,
        )
    return merged


def _eval_time(
    tp: TimePoint | None, prefix: str, flags: set[str]
) -> tuple[TimePointOut | None, datetime | None]:
    if tp is None:
        return None, None
    raw = (tp.raw or "").strip()
    precision = (tp.precision or "unknown").strip().lower()
    if precision not in {"datetime", "date", "unknown"}:
        flags.add(f"{prefix}_precision_invalid")
        precision = "unknown"
    dt: datetime | None = None
    if tp.local and str(tp.local).strip():
        text = str(tp.local).strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            flags.add(f"{prefix}_time_invalid")
            precision = "unknown"
        else:
            if parsed.tzinfo is None:
                flags.add(f"{prefix}_timezone_missing")
                parsed = parsed.replace(tzinfo=SHANGHAI)
            else:
                parsed = parsed.astimezone(SHANGHAI)
            dt = parsed
    at = dt.isoformat() if dt is not None else None
    if at is None and precision in {"datetime", "date"}:
        flags.add(f"{prefix}_time_unresolved")
        precision = "unknown"
    if at is not None and precision == "unknown":
        flags.add(f"{prefix}_precision_invalid")
    if dt and precision == "date" and (dt.hour, dt.minute, dt.second) != (23, 59, 59):
        flags.add(f"{prefix}_date_end_invalid")
    if at is not None and not raw:
        flags.add(f"{prefix}_raw_missing")
    return TimePointOut(raw=raw, at=at, precision=precision), dt  # type: ignore[arg-type]


def _evidence_out(message: NormalizedMessage, quote: str, verified: bool) -> EvidenceOut:
    return EvidenceOut(
        message_id=message.id,
        quote=quote,
        verified=verified,
        platform=message.source,
        conversation_id=message.conversation_id,
        conversation_name=message.conversation_name,
        sender_name=message.sender_name,
        timestamp=message.ts_iso,
        is_self=message.is_self,
    )


def _matches_literal_time(raw: str, dt: datetime, refs=()) -> bool:
    """Check the claimed local time against the timestamps of its evidence."""
    roll = bool(re.search(r"(?<!\d)24(?::00|点(?:00分)?)", raw))
    if roll:
        if dt.hour or dt.minute:
            return False
        dt -= timedelta(days=1)
    for ts in refs:
        ref = datetime.fromtimestamp(ts, SHANGHAI)
        days = {"今天":0, "今日":0, "今晚":0, "明天":1, "明日":1, "明晚":1, "后天":2, "大后天":3}
        for token in re.findall("大后天|后天|今天|今日|今晚|明天|明日|明晚", raw):
            if dt.date() != (ref + timedelta(days=days[token])).date():
                return False
        for week, day in re.findall(r"(下下|本|这|下)(?:周|星期|礼拜)([一二三四五六日天])", raw):
            delta = 7 * {"下下":2, "下":1}.get(week, 0) + "一二三四五六日".index(day.replace("天","日")) - ref.weekday()
            if dt.date() != (ref + timedelta(days=delta)).date():
                return False
        for day in re.findall(r"(?<![本这下])(?:周|星期|礼拜)([一二三四五六日天])", raw):
            if dt.weekday() != "一二三四五六日".index(day.replace("天","日")):
                return False
        for count, unit in re.findall(r"(\d{1,4})(小时|天)内", raw):
            target = ref + timedelta(hours=int(count)*(24 if unit=="天" else 1))
            if abs((dt-target).total_seconds()) >= 60:
                return False

    dates = re.findall(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]", raw)
    if len(dates) > 1:
        return False
    if len(dates) == 1:
        year, month, day = dates[0]
        if not year:
            for ts in refs:
                ref = datetime.fromtimestamp(ts, SHANGHAI)
                if dt.year != ref.year + int(int(month) < ref.month and ref.month - int(month) >= 6):
                    return False
        if (year and int(year) != dt.year) or (int(month), int(day)) != (dt.month, dt.day):
            return False
    clocks = re.findall(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", raw)
    for hour, minute in re.findall(r"(?<!\d)(\d{1,2}|十[一二]?|[一二两三四五六七八九])点(半|\d{1,2}分?)?", raw):
        h = int(hour) if hour.isdigit() else "零一二三四五六七八九十".index(hour[0].replace("两","二")) + ({"十一":1,"十二":2}.get(hour,0))
        clocks.append((h, 30 if minute=="半" else int(minute.rstrip("分") or 0)))
    if len(clocks) > 1:
        return False
    if len(clocks) == 1:
        hour, minute = map(int, clocks[0])
        if hour < 12 and any(word in raw for word in ("下午", "晚上", "傍晚", "今晚", "明晚", "中午")):
            hour += 12
        if hour == 24 and (not roll or minute != 0):
            return False
        if hour != 24 and (hour, minute) != (dt.hour, dt.minute):
            return False
    return True


def validate_draft(
    draft: RawDraft, messages: dict[str, NormalizedMessage]
) -> TaskOut:
    """Validate evidence, time and category; any defect routes the item to review."""

    item = draft.item
    flags: set[str] = set()
    title = (item.title or "").strip()
    if not title:
        title = "未命名事项"
        flags.add("title_missing")
    action = (item.action or "").strip()

    evidence_out: list[EvidenceOut] = []
    verified_pairs: list[tuple[NormalizedMessage, str]] = []
    for evidence in item.evidence:
        message = (
            messages.get(evidence.message_id)
            if evidence.message_id in draft.allowed_ids
            else None
        )
        quote = (evidence.quote or "").strip()
        if message is None:
            flags.add("evidence_message_invalid")
            evidence_out.append(
                EvidenceOut(
                    message_id=evidence.message_id,
                    quote=quote,
                    verified=False,
                )
            )
            continue
        if not quote:
            flags.add("evidence_quote_empty")
            verified = False
        else:
            needle = normalize_for_match(quote)
            verified = bool(needle) and needle in normalize_for_match(message.content)
            if not verified:
                flags.add("evidence_quote_unverified")
        evidence_out.append(_evidence_out(message, quote, verified))
        if verified:
            verified_pairs.append((message, quote))

    if not evidence_out:
        flags.add("evidence_missing")
    if evidence_out and not verified_pairs:
        flags.add("no_verified_evidence")

    deadline_out, deadline_dt = _eval_time(item.deadline, "deadline", flags)
    event_out, event_dt = _eval_time(item.event_start, "event_start", flags)

    verified_contents = [normalize_for_match(message.content) for message, _ in verified_pairs]
    for prefix, time_out in (("deadline", deadline_out), ("event_start", event_out)):
        if time_out is None or not time_out.raw or not time_out.at:
            continue
        raw_norm = normalize_for_match(time_out.raw)
        if re.search(r"暂定|另行通知|尽快|待定|拟于|预计|本周内|这周内|周[一二三四五六日天]之前|收到.{0,6}后", raw_norm):
            flags.add(f"{prefix}_ambiguous")
        if any(re.search(r"暂定|另行通知|时间待定|具体时间另行|收到.{0,6}后", q) and raw_norm in normalize_for_match(q) for _,q in verified_pairs):
            flags.add(f"{prefix}_ambiguous")
        if not raw_norm or not any(raw_norm in content for content in verified_contents):
            flags.add(f"{prefix}_not_grounded")
            continue
        dt = deadline_dt if prefix == "deadline" else event_dt
        if dt and not _matches_literal_time(raw_norm, dt, [m.ts for m, _ in verified_pairs if raw_norm in normalize_for_match(m.content)]):
            flags.add(f"{prefix}_literal_mismatch")

    if item.category == "must_do":
        if item.deadline is None:
            flags.add("deadline_missing")
        elif deadline_out is None or not deadline_out.at:
            flags.add("deadline_unresolved")
        if not action:
            flags.add("action_missing")
    elif item.category == "event":
        if item.event_start is None:
            flags.add("event_time_missing")
        elif event_out is None or not event_out.at:
            flags.add("event_time_unresolved")
    elif item.category == "maybe":
        if item.deadline is None and item.event_start is None:
            flags.add("maybe_without_time")

    if not (item.relevance_reason or "").strip():
        flags.add("relevance_reason_missing")

    confidence = float(item.confidence)
    if not math.isfinite(confidence):
        confidence = 0.0
        flags.add("confidence_invalid")
    elif confidence < 0.0 or confidence > 1.0:
        confidence = max(0.0, min(1.0, confidence))
        flags.add("confidence_out_of_range")
    if confidence < LOW_CONFIDENCE:
        flags.add("low_confidence")

    if verified_pairs:
        earliest_message_ts = min(message.ts for message, _ in verified_pairs)
        for prefix, dt in (("deadline", deadline_dt), ("event_start", event_dt)):
            if dt is not None and dt.timestamp() < earliest_message_ts - 86_400:
                flags.add(f"{prefix}_before_message")

    if item.category == "maybe":
        status = "needs_review"
    elif flags:
        status = "needs_review"
    else:
        status = item.category

    # Keep verified evidence first, then by timestamp, so the digest and UI can
    # show the proof next to the task without searching.
    sorted_evidence = sorted(
        enumerate(evidence_out),
        key=lambda pair: (
            0 if pair[1].verified else 1,
            pair[1].timestamp or "9999",
            pair[0],
        ),
    )
    evidence_out = [entry for _, entry in sorted_evidence]

    time_identity = "|".join(
        (
            deadline_out.at or (_time_key(item.deadline)) if (item.deadline and deadline_out) else "",
            event_out.at or (_time_key(item.event_start)) if (item.event_start and event_out) else "",
        )
    )
    origin = sorted({(e.platform, e.conversation_id or e.conversation_name or "") for e in evidence_out if e.verified})
    task_id = "t_" + hashlib.sha256(
        f"{origin}|{normalize_for_match(title)}|{item.category}|{time_identity}".encode("utf-8")
    ).hexdigest()[:12]
    steps = _unique(item.steps)
    uncertainties = _unique(item.uncertainties)

    return TaskOut(
        id=task_id,
        status=status,  # type: ignore[arg-type]
        ai_category=item.category,
        title=title,
        action=action,
        steps=steps,
        deadline=deadline_out,
        event_start=event_out,
        relevance_reason=(item.relevance_reason or "").strip(),
        confidence=confidence,
        review_flags=sorted(flags),
        uncertainties=uncertainties,
        evidence=evidence_out,
        recurrence=item.recurrence,
    )


def assemble_tasks(
    drafts: list[RawDraft], messages: dict[str, NormalizedMessage]
) -> list[TaskOut]:
    groups = {}
    for draft in drafts:
        origin = frozenset((messages[e.message_id].source, messages[e.message_id].conversation_id)
                           for e in draft.item.evidence
                           if e.message_id in messages and e.message_id in draft.allowed_ids)
        groups.setdefault(origin, []).append(draft)
    tasks = [validate_draft(draft, messages) for group in groups.values() for draft in merge_drafts(group)]
    rank = {"must_do": 0, "needs_review": 1, "event": 2}

    def sort_key(task: TaskOut) -> tuple[int, str, str]:
        timestamp = (
            (task.deadline.at if task.deadline and task.deadline.at else "")
            or (task.event_start.at if task.event_start and task.event_start.at else "")
            or "9999"
        )
        return rank[task.status], timestamp, task.title

    return sorted(tasks, key=sort_key)
