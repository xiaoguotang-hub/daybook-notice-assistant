"""Orchestrate batching -> DeepSeek -> grounded tasks, with cache and errors."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Callable, Protocol

from .batching import Batch, build_batches
from .cache import ResponseCache
from .client import DeepSeekAuthError
from .models import NormalizedMessage, TaskOut
from .prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt
from .tasks import RawDraft, AIPayloadError, assemble_tasks, parse_ai_payload


class Extractor(Protocol):
    def complete(self, system_prompt: str, user_prompt: str): ...


@dataclass
class ExtractionRun:
    tasks: list[TaskOut] = field(default_factory=list)
    errors: list[dict[str, object]] = field(default_factory=list)
    batch_count: int = 0
    batches_succeeded: int = 0
    batches_cached: int = 0
    usage: dict[str, int] = field(default_factory=dict)


def failure(exc):
    code = getattr(exc, "code", "")
    if isinstance(code, str) and code.startswith("ai_"):
        return code[3:], str(exc)
    reason = str(exc)
    for token, kind, message in (("HTTP 401","auth","模型鉴权失败，请检查 API Key 和权限"),("HTTP 403","auth","模型鉴权失败，请检查 API Key 和权限"),
            ("HTTP 402","balance","模型账户余额不足"),("HTTP 429","rate_limit","模型请求受限，请稍后手动重试"),
            ("HTTP 5","upstream","模型服务暂不可用"),("HTTP 404","not_found","模型或接口地址不存在"),
            ("HTTP 400","request","请检查模型配置和输入长度"),
            ("Timeout","timeout","模型请求超时"),("URLError","network","网络连接失败"),("Connection","network","网络连接失败")):
        if token in reason or token in type(exc).__name__:
            return kind, message
    return "model_call", f"模型调用失败（{type(exc).__name__}）"


def run_extraction(
    messages: list[NormalizedMessage],
    profile: dict,
    extractor: Extractor,
    *,
    model: str,
    cache: ResponseCache | None = None,
    max_messages: int = 120,
    max_chars: int = 24_000,
    overlap_messages: int = 6,
    progress: Callable[[str], None] | None = None,
) -> ExtractionRun:
    # Preserve the original message ID and verify quotes against the full original.
    slices=[]
    for m in messages:
        if max_chars<1 or len(m.content)<=max_chars:
            slices.append(m)
            continue
        step=max_chars-min(128,max_chars//8)
        for start in range(0,len(m.content),step):
            slices.append(replace(m,content=m.content[start:start+max_chars]))
            if start+max_chars>=len(m.content):
                break
    batches = build_batches(
        slices,
        max_messages=max_messages,
        max_chars=max_chars,
        overlap_messages=overlap_messages,
    )
    run = ExtractionRun(
        batch_count=len(batches),
        usage={
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "prompt_cache_hit_tokens": 0,
            "total_tokens": 0,
        },
    )
    messages_by_id = {m.id: m for m in messages}
    drafts: list[RawDraft] = []

    for index, batch in enumerate(batches, start=1):
        user_prompt = build_user_prompt(batch, profile)
        cache_key = None
        content: str | None = None
        cached = False
        if cache is not None:
            cache_key = cache.make_key(
                model=model,
                prompt_version=PROMPT_VERSION,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
            cached_payload = cache.get(cache_key)
            if cached_payload is not None:
                # Older versions cached replies before validating their schema.
                try:
                    items, item_issues = parse_ai_payload(cached_payload["content"])
                except AIPayloadError:
                    pass
                else:
                    cached = not item_issues

        if not cached:
            try:
                completion = extractor.complete(SYSTEM_PROMPT, user_prompt)
            except DeepSeekAuthError:
                raise
            except Exception as exc:  # noqa: BLE001 - report the batch, keep other batches
                kind, message = failure(exc)
                run.errors.append(
                    {
                        "kind": kind,
                        "batch_id": batch.id,
                        "message": message,
                        "recoverable": True,
                    }
                )
                if progress:
                    progress(f"batch {index}/{len(batches)} {batch.id}: model call failed")
                if kind in {"auth","balance","rate_limit","timeout","network","upstream","request","not_found"}:
                    break
                continue
            content = getattr(completion, "content", None)
            if not isinstance(content, str) or not content.strip():
                run.errors.append(
                    {
                        "kind": "model_output",
                        "batch_id": batch.id,
                        "message": "模型返回空内容",
                        "recoverable": True,
                    }
                )
                continue
            for usage_key in run.usage:
                value = getattr(completion, usage_key, 0) or 0
                try:
                    run.usage[usage_key] += int(value)
                except (TypeError, ValueError):
                    pass

            try:
                items, item_issues = parse_ai_payload(content)
            except AIPayloadError as exc:
                run.errors.append(
                    {
                        "kind": "model_output",
                        "batch_id": batch.id,
                        "message": str(exc)[:600],
                        "recoverable": True,
                    }
                )
                if progress:
                    progress(f"batch {index}/{len(batches)} {batch.id}: invalid JSON payload")
                continue

            if not item_issues and cache is not None and cache_key is not None:
                try:
                    cache.put(cache_key, completion=completion)
                except OSError:
                    # A cache write failure must not discard a valid extraction.
                    if progress:
                        progress(f"batch {index}/{len(batches)} {batch.id}: cache unavailable")

        if item_issues:
            run.errors.append(
                {
                    "kind": "item_schema",
                    "batch_id": batch.id,
                    "message": "；".join(item_issues)[:1000],
                    "count": len(item_issues),
                    "recoverable": True,
                }
            )
        allowed_ids = frozenset(m.id for m in batch.messages)
        for item in items:
            drafts.append(RawDraft(item=item, allowed_ids=allowed_ids, batch_ids=(batch.id,)))
        if not item_issues:
            run.batches_succeeded += 1
        if cached:
            run.batches_cached += 1
        if progress:
            progress(
                f"batch {index}/{len(batches)} {batch.id}: "
                f"{'cached' if cached else 'ok'}, {len(items)} item(s)"
            )

    run.tasks = assemble_tasks(drafts, messages_by_id)
    return run
