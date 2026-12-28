"""Group normalised messages into bounded conversation batches for the model."""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass

from .models import NormalizedMessage


@dataclass(frozen=True)
class Batch:
    id: str
    source: str
    conversation_id: str
    conversation_name: str
    conversation_type: str
    part: int
    total_parts: int
    messages: tuple[NormalizedMessage, ...]


def _batch_id(messages: list[NormalizedMessage], part: int) -> str:
    first = messages[0]
    last = messages[-1]
    seed = "|".join(
        (first.source, first.conversation_id, first.id, last.id, str(part))
    )
    return "b_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:10]


def build_batches(
    messages: list[NormalizedMessage],
    *,
    max_messages: int = 120,
    max_chars: int = 24_000,
    overlap_messages: int = 6,
) -> list[Batch]:
    """Split each conversation chronologically, with a small overlapping tail.

    A single very long message is kept intact: silently truncating a notice
    would risk losing its deadline. Overlap gives the model some context for
    follow-up messages; duplicate extractions are merged later.
    """

    if max_messages < 1:
        raise ValueError("max_messages must be >= 1")
    if max_chars < 1:
        raise ValueError("max_chars must be >= 1")
    if overlap_messages < 0:
        raise ValueError("overlap_messages must be >= 0")

    groups: dict[tuple[str, str, str], list[NormalizedMessage]] = defaultdict(list)
    for message in messages:
        groups[(message.source, message.account_id, message.conversation_id)].append(message)

    batches: list[Batch] = []
    for key in sorted(groups):
        conv = sorted(groups[key], key=lambda m: m.ts)
        windows: list[list[NormalizedMessage]] = []
        start = 0
        n = len(conv)
        while start < n:
            end = start
            chars = 0
            while end < n:
                size = len(conv[end].content)
                if end > start and (
                    end - start >= max_messages or chars + size > max_chars
                ):
                    break
                chars += size
                end += 1
            if end == start:  # a single oversized message still makes progress
                end = start + 1
            windows.append(conv[start:end])
            if end >= n:
                break
            # Never let overlap exceed half of a char-limited window. Otherwise
            # a short window could shift by only one message per batch and
            # multiply API cost without adding context.
            effective_overlap = min(overlap_messages, (end - start) // 2)
            start = end - effective_overlap

        for index, window in enumerate(windows, start=1):
            first = window[0]
            batches.append(
                Batch(
                    id=_batch_id(window, index),
                    source=first.source,
                    conversation_id=first.conversation_id,
                    conversation_name=first.conversation_name,
                    conversation_type=first.conversation_type,
                    part=index,
                    total_parts=len(windows),
                    messages=tuple(window),
                )
            )
    return batches
