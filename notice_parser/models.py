"""Lightweight dataclass models shared by ingestion, validation and output.

The parser deliberately uses only the standard library for its data models and
HTTP calls, so it can run without compiled third-party wheels.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Literal


class _Dumpable:
    """Small compatibility helper used by output/tests."""

    def model_dump(self, *args, **kwargs) -> dict:
        return dataclasses.asdict(self)


@dataclass(frozen=True)
class NormalizedMessage(_Dumpable):
    """A message after normalising chatlog-keeper's WeChat/QQ shapes."""

    id: str
    source: str
    account_id: str
    conversation_id: str
    conversation_type: Literal["group", "direct", "unknown"]
    conversation_name: str
    sender_name: str
    is_self: bool | None
    ts: float
    ts_iso: str
    content: str
    msg_type: str | None = None
    source_offset: str | None = None


@dataclass
class UnresolvedRecord(_Dumpable):
    message_id: str
    source: str
    conversation_id: str
    conversation_name: str
    sender_name: str
    timestamp: str
    reason: str


@dataclass
class TimePoint(_Dumpable):
    raw: str = ""
    local: str | None = None
    precision: str = "unknown"


@dataclass
class Evidence(_Dumpable):
    message_id: str
    quote: str


@dataclass
class RawItem(_Dumpable):
    """The shape we ask DeepSeek to return for one item."""

    category: Literal["must_do", "event", "maybe"]
    title: str
    action: str = ""
    steps: list[str] = field(default_factory=list)
    deadline: TimePoint | None = None
    event_start: TimePoint | None = None
    relevance_reason: str = ""
    confidence: float = 0.0
    evidence: list[Evidence] = field(default_factory=list)
    uncertainties: list[str] = field(default_factory=list)
    recurrence: dict[str, Any] | None = None


@dataclass
class TimePointOut(_Dumpable):
    raw: str = ""
    at: str | None = None
    precision: Literal["datetime", "date", "unknown"] = "unknown"


@dataclass
class EvidenceOut(_Dumpable):
    message_id: str
    quote: str
    verified: bool
    platform: str = ""
    conversation_id: str = ""
    conversation_name: str = ""
    sender_name: str = ""
    timestamp: str = ""
    is_self: bool | None = None


@dataclass
class TaskOut(_Dumpable):
    """Final, validated task written to tasks.json and shown to the user."""

    id: str
    status: Literal["must_do", "event", "needs_review"]
    ai_category: Literal["must_do", "event", "maybe"]
    title: str
    action: str = ""
    steps: list[str] = field(default_factory=list)
    deadline: TimePointOut | None = None
    event_start: TimePointOut | None = None
    relevance_reason: str = ""
    confidence: float = 0.0
    review_flags: list[str] = field(default_factory=list)
    uncertainties: list[str] = field(default_factory=list)
    evidence: list[EvidenceOut] = field(default_factory=list)
    recurrence: dict[str, Any] | None = None


@dataclass
class TasksFile(_Dumpable):
    generated_at: str
    schema_version: str = "0.1"
    tasks: list[TaskOut] = field(default_factory=list)
    unresolved: list[UnresolvedRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
