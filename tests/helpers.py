from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Callable

from notice_parser.client import Completion
from notice_parser.ingest import SHANGHAI
from notice_parser.models import NormalizedMessage


def make_message(
    content: str,
    *,
    id: str = "m_0123456789ab",
    ts_local: str = "2026-09-07T10:32:00+08:00",
    sender: str = "王老师",
    conversation_id: str = "20001@chatroom",
    conversation_name: str = "XX学院2022级通知群",
    source: str = "wechat",
    is_self: bool | None = False,
) -> NormalizedMessage:
    dt = datetime.fromisoformat(ts_local).astimezone(SHANGHAI)
    return NormalizedMessage(
        id=id,
        source=source,
        account_id="demo-account",
        conversation_id=conversation_id,
        conversation_type="group",
        conversation_name=conversation_name,
        sender_name=sender,
        is_self=is_self,
        ts=dt.timestamp(),
        ts_iso=dt.isoformat(),
        content=content,
    )


class FakeDeepSeek:
    """Deterministic stand-in for DeepSeekClient, driven by a builder callback."""

    def __init__(self, builder: Callable[[dict[str, Any], int], list[dict[str, Any]]]):
        self.builder = builder
        self.calls = 0

    def complete(self, system_prompt: str, user_prompt: str) -> Completion:
        self.calls += 1
        if not system_prompt.strip():
            raise AssertionError("missing system prompt")
        payload = json.loads(user_prompt.split("\n", 1)[1])
        items = self.builder(payload, self.calls)
        return Completion(
            content=json.dumps({"items": items}, ensure_ascii=False),
            model="deepseek-flash",
            finish_reason="stop",
            prompt_tokens=100,
            completion_tokens=20,
            prompt_cache_hit_tokens=3,
            total_tokens=120,
        )


class FakeJSONModel:
    """Like FakeDeepSeek, but builder returns the entire JSON object."""

    def __init__(self, builder: Callable[[dict[str, Any], int], dict[str, Any]]):
        self.builder = builder
        self.calls = 0

    def complete(self, system_prompt: str, user_prompt: str) -> Completion:
        self.calls += 1
        if not system_prompt.strip():
            raise AssertionError("missing system prompt")
        payload = json.loads(user_prompt.split("\n", 1)[1])
        return Completion(
            content=json.dumps(self.builder(payload, self.calls), ensure_ascii=False),
            model="deepseek-flash",
            finish_reason="stop",
            prompt_tokens=100,
            completion_tokens=20,
            prompt_cache_hit_tokens=3,
            total_tokens=120,
        )
