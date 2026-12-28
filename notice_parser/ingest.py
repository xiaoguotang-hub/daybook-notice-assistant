"""Read and normalise chatlog-keeper exports.

Supported inputs:
* ``wechat_messages.json`` / ``qq_messages.json`` (JSON list of raw records);
* NDJSON from ``chatlog-keeper receive`` / ``watch`` (message events).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import NormalizedMessage, UnresolvedRecord


SHANGHAI = timezone(timedelta(hours=8), name="Asia/Shanghai")
PLACEHOLDER_RE = re.compile(
    r"^\[(?:(?:图片|视频|语音)(?:\s*\d+\s*s)?|表情(?::.*|#.*)?|位置(?::.*)?|名片(?::.*)?|通话.*?)\]$"
)


class InputError(ValueError):
    """The input cannot be read safely or is not in a supported format."""


@dataclass(frozen=True)
class RawEnvelope:
    record: dict[str, Any]
    event_id: str | None = None
    source: str | None = None
    ordinal: int = 0


@dataclass
class LoadedInput:
    envelopes: list[RawEnvelope]
    file_format: str
    message_events: int
    ignored_events: int
    source_hint: str | None


def infer_source_from_name(path: Path) -> str | None:
    name = path.name.lower()
    if "wechat" in name or "weixin" in name:
        return "wechat"
    if "qq" in name:
        return "qq"
    return None


def _objects_to_envelopes(objects: list[Any], *, start_ordinal: int = 0) -> tuple[list[RawEnvelope], int]:
    envelopes: list[RawEnvelope] = []
    ignored = 0
    for offset, obj in enumerate(objects):
        ordinal = start_ordinal + offset
        if not isinstance(obj, dict):
            raise InputError(f"第 {ordinal + 1} 条不是 JSON 对象")
        event = obj.get("event")
        if event == "message":
            record = obj.get("record")
            if not isinstance(record, dict):
                raise InputError(f"第 {ordinal + 1} 条的 message event 缺少 record 对象")
            envelopes.append(
                RawEnvelope(
                    record=record,
                    event_id=str(obj.get("event_id") or "") or None,
                    source=str(obj.get("source") or "") or None,
                    ordinal=ordinal,
                )
            )
        elif event is not None:
            # window_end, ready, checkpoint etc. are protocol frames, not messages.
            ignored += 1
        elif isinstance(obj.get("messages"), list):
            nested, nested_ignored = _objects_to_envelopes(obj["messages"], start_ordinal=ordinal)
            envelopes.extend(nested)
            ignored += nested_ignored
        else:
            envelopes.append(RawEnvelope(record=obj, ordinal=ordinal))
    return envelopes, ignored


def _parse_input_text(text: str) -> tuple[list[RawEnvelope], int, str]:
    if not text.strip():
        raise InputError("输入文件为空")
    try:
        data = json.loads(text)
        if isinstance(data, list):
            objects = data
        elif isinstance(data, dict) and isinstance(data.get("messages"), list) and "event" not in data:
            objects = data["messages"]
        else:
            objects = [data]
        envelopes, ignored = _objects_to_envelopes(objects)
        fmt = "json"
    except json.JSONDecodeError:
        envelopes = []
        ignored = 0
        objects = []
        for lineno, line in enumerate(text.split("\n"), start=1):
            if not line.strip():
                continue
            try:
                objects.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise InputError(f"不是合法的 JSON 或 NDJSON（第 {lineno} 行：{exc.msg}）") from exc
        envelopes, ignored = _objects_to_envelopes(objects)
        fmt = "ndjson"
    if not envelopes:
        raise InputError("输入中没有消息记录（window_end 等协议帧不算消息）")
    return envelopes, ignored, fmt


def load_input_text(
    text: str, *, source_hint: str | None = None, source_name: str = "stream.ndjson"
) -> LoadedInput:
    """Load messages from NDJSON or a JSON list already held in memory."""

    envelopes, ignored, fmt = _parse_input_text(text)
    hint = (source_hint or infer_source_from_name(Path(source_name)) or "").lower() or None
    if hint in {"wx", "weixin"}:
        hint = "wechat"
    if hint not in {None, "wechat", "qq"}:
        raise InputError("--source 只能是 wechat 或 qq")
    return LoadedInput(
        envelopes=envelopes,
        file_format=fmt,
        message_events=len(envelopes),
        ignored_events=ignored,
        source_hint=hint,
    )


def load_input(path: str | Path, *, source_hint: str | None = None) -> LoadedInput:
    p = Path(path).expanduser()
    if not p.exists():
        raise InputError(f"输入文件不存在：{p}")
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise InputError(f"无法读取输入文件：{exc}") from exc
    envelopes, ignored, fmt = _parse_input_text(text)

    hint = (source_hint or infer_source_from_name(p) or "").lower() or None
    if hint in {"wx", "weixin"}:
        hint = "wechat"
    if hint not in {None, "wechat", "qq"}:
        raise InputError("--source 只能是 wechat 或 qq")
    return LoadedInput(
        envelopes=envelopes,
        file_format=fmt,
        message_events=len(envelopes),
        ignored_events=ignored,
        source_hint=hint,
    )


def _first_text(row: dict[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = row.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text and text not in {"0", "None", "null"}:
            return text
    return ""


def _normalise_source(value: Any) -> str | None:
    raw = str(value or "").strip().lower()
    if raw in {"wechat", "weixin", "wx", "wechat_group"}:
        return "wechat"
    if raw in {"qq", "ntqq", "qqnt"}:
        return "qq"
    return None


def _infer_source(row: dict[str, Any], envelope: RawEnvelope, hint: str | None) -> str:
    for candidate in (envelope.source, hint, row.get("source")):
        src = _normalise_source(candidate)
        if src:
            return src
    if any(k in row for k in ("sender_wxid", "chat_room", "sender")):
        return "wechat"
    if any(k in row for k in ("sender_qq", "chat_uid", "sender_name")):
        return "qq"
    return "unknown"


def _to_epoch(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ts) or ts <= 0:
        return None
    if ts > 10_000_000_000:  # milliseconds
        ts /= 1000.0
    return ts


def _parse_ts(row: dict[str, Any]) -> float:
    ts = _to_epoch(row.get("ts"))
    if ts is not None:
        return ts
    iso = row.get("ts_iso") or row.get("timestamp")
    if isinstance(iso, str) and iso.strip():
        try:
            dt = datetime.fromisoformat(iso.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=SHANGHAI)
            return dt.timestamp()
        except ValueError:
            pass
    if isinstance(iso, (int, float)) and not isinstance(iso, bool):
        parsed = _to_epoch(iso)
        if parsed is not None:
            return parsed
    raise InputError("消息缺少有效时间（ts / ts_iso）")


def _conversation_type(row: dict[str, Any], conversation_id: str) -> str:
    raw = str(
        row.get("conversation_type")
        or row.get("chat_kind")
        or row.get("chat_type")
        or ""
    ).strip().lower()
    if raw in {"group", "groupchat", "群聊", "群"}:
        return "group"
    if raw in {"direct", "friend", "private", "私聊", "single"}:
        return "direct"
    is_group = row.get("is_group_chat")
    if isinstance(is_group, bool):
        return "group" if is_group else "direct"
    if conversation_id.endswith("@chatroom"):
        return "group"
    return "unknown"


def _stable_id(
    *,
    source: str,
    account_id: str,
    conversation_id: str,
    ts: float,
    sender_key: str,
    content: str,
    unique_hint: str,
    ordinal: int,
) -> str:
    parts = [
        source,
        account_id,
        conversation_id,
        f"{ts:.6f}",
        sender_key,
        content,
        unique_hint,
        "" if unique_hint else str(ordinal),
    ]
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
    return "m_" + digest[:12]


@dataclass
class NormalizeStats:
    input_messages: int = 0
    selected_messages: int = 0
    skipped_non_group: int = 0
    skipped_conversation_filter: int = 0
    skipped_empty: int = 0
    skipped_media_placeholder: int = 0
    duplicate_messages: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "input_messages": self.input_messages,
            "selected_messages": self.selected_messages,
            "skipped_non_group": self.skipped_non_group,
            "skipped_conversation_filter": self.skipped_conversation_filter,
            "skipped_empty": self.skipped_empty,
            "skipped_media_placeholder": self.skipped_media_placeholder,
            "duplicate_messages": self.duplicate_messages,
        }


def normalize_records(
    loaded: LoadedInput,
    *,
    include_direct: bool = False,
    conversation_filters: Iterable[str] = (),
) -> tuple[list[NormalizedMessage], list[UnresolvedRecord], NormalizeStats]:
    """Return normalised messages, unresolved media, and ingestion counts."""

    filters = [f.strip().lower() for f in conversation_filters if f and f.strip()]
    messages: list[NormalizedMessage] = []
    unresolved: list[UnresolvedRecord] = []
    stats = NormalizeStats(input_messages=len(loaded.envelopes))
    seen_ids: set[str] = set()

    for envelope in loaded.envelopes:
        row = envelope.record
        source = _infer_source(row, envelope, loaded.source_hint)
        conversation_id = _first_text(
            row, ("conversation_id", "chat_uid", "thread_id", "chat_room", "chat_name")
        ) or "unknown"
        conversation_name = _first_text(
            row, ("chat_name", "chat_room", "conversation_name")
        ) or conversation_id
        conversation_type = _conversation_type(row, conversation_id)

        if conversation_type != "group":
            if not include_direct:
                stats.skipped_non_group += 1
                continue
        if filters and not any(
            f in conversation_id.lower() or f in conversation_name.lower() for f in filters
        ):
            stats.skipped_conversation_filter += 1
            continue

        content = row.get("content")
        if not isinstance(content, str) or not content.strip():
            stats.skipped_empty += 1
            continue
        stripped = content.strip()

        ts = _parse_ts(row)
        ts_iso = datetime.fromtimestamp(ts, tz=SHANGHAI).isoformat()

        account_id = str(row.get("account_id") or "")
        sender_name = _first_text(
            row,
            (
                "sender_name",
                "sender",
                "sender_display_name",
                "sender_wxid",
                "sender_qq",
            ),
        ) or "未知成员"
        sender_key = _first_text(
            row, ("sender_wxid", "sender_uid", "sender_qq", "sender_name", "sender")
        )
        unique_hint = str(
            envelope.event_id
            or row.get("server_id")
            or row.get("msg_id")
            or row.get("source_offset")
            or ""
        )
        message_id = _stable_id(
            source=source,
            account_id=account_id,
            conversation_id=conversation_id,
            ts=ts,
            sender_key=sender_key,
            content=content,
            unique_hint=unique_hint,
            ordinal=envelope.ordinal,
        )
        if message_id in seen_ids:
            stats.duplicate_messages += 1
            continue
        seen_ids.add(message_id)

        is_self_raw = row.get("is_self")
        is_self: bool | None = is_self_raw if isinstance(is_self_raw, bool) else None
        if is_self is None and source == "qq":
            s_qq = _first_text(row, ("sender_qq",))
            if s_qq.isdigit() and account_id.isdigit():
                is_self = int(s_qq) == int(account_id)

        if PLACEHOLDER_RE.fullmatch(stripped):
            stats.skipped_media_placeholder += 1
            unresolved.append(
                UnresolvedRecord(
                    message_id=message_id,
                    source=source,
                    conversation_id=conversation_id,
                    conversation_name=conversation_name,
                    sender_name=sender_name,
                    timestamp=ts_iso,
                    reason="media_placeholder",
                )
            )
            continue

        msg_type = row.get("msg_type")
        msg_type_text = None if msg_type is None else str(msg_type)
        messages.append(
            NormalizedMessage(
                id=message_id,
                source=source,
                account_id=account_id,
                conversation_id=conversation_id,
                conversation_type=conversation_type,  # type: ignore[arg-type]
                conversation_name=conversation_name,
                sender_name=sender_name,
                is_self=is_self,
                ts=ts,
                ts_iso=ts_iso,
                content=content,
                msg_type=msg_type_text,
                source_offset=str(row.get("source_offset") or "") or None,
            )
        )

    messages.sort(key=lambda m: m.ts)
    stats.selected_messages = len(messages)
    return messages, unresolved, stats
