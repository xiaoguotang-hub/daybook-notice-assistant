"""Incremental per-conversation sync: chatlog-keeper → parser → SQLite."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Protocol

from notice_parser.cache import ResponseCache
from notice_parser.client import DeepSeekAuthError, DeepSeekClient, DeepSeekError
from notice_parser.config import Settings
from notice_parser.ingest import LoadedInput, normalize_records
from notice_parser.pipeline import run_extraction
from notice_parser.profiles import ProfileError, load_profile

from . import briefing, coverage, safety
from .exporter import ChatlogKeeper, ExporterError, locator
from .store import SHANGHAI, Store, now_iso
from .visual import Interrupted, VisualError, is_visual, load_anchor, load_anchor_context, read_group as read_visual_group

VISUAL_ABORT_CODES = {
    "visual_interrupted",
    "visual_unavailable",
    "visual_ready_timeout",
    "visual_input_blocked",
    "visual_ocr_unavailable",
    "visual_search_unavailable",
    "visual_title_mismatch",
}


RETRY_ANALYSIS = {"ai_timeout", "ai_network", "ai_upstream", "ai_model_call",
                  "ai_model_output", "ai_item_schema", "ai_error"}
RETRY_CAPTURE = {"visual_page_gap", "visual_empty", "visual_anchor_missing",
                 "visual_bottom", "visual_group_not_found", "visual_timeout"}
RETRY_EXPORT = {"timeout", "incomplete_window", "invalid_stream", "unreadable_record",
                "exporter_internal", "invalid_record", "invalid_output"}


def read_qq_gaps(store, sid):
    """None means a damaged ledger. Never clear it or advance this source."""
    try:
        value = json.loads(store.get_meta(f"qq_gaps:{sid}", "{}"))
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or any(
        not isinstance(key, str) or len(key) != 64 or
        any(c not in "0123456789abcdef" for c in key) or
        type(ts) is not int or not 0 < ts < 253402300800
        for key, ts in value.items()
    ):
        return None
    return value


def _qq_gap_default(ts, now_ts=None, error_code=""):
    return {
        "error_code": str(error_code or ""),
        "first_seen": int(now_ts) if now_ts is not None else None,
        "attempts": 0,
        "last_attempt": None,
        "next_retry": 0,
        "ack_until": 0,
        "acknowledged_at": None,
    }


def _gap_backoff(attempts):
    return min(86400, 3600 * (2 ** max(0, min(int(attempts) - 1, 5))))


def read_qq_gap_meta(store, sid):
    """Best-effort metadata companion to the stable qq_gaps ledger."""

    try:
        value = json.loads(store.get_meta(f"qq_gap_meta:{sid}", "{}"))
    except (TypeError, ValueError, RecursionError):
        return {}
    if not isinstance(value, dict):
        return {}
    result = {}
    for token, entry in value.items():
        if (not isinstance(token, str) or len(token) != 64
                or any(c not in "0123456789abcdef" for c in token)
                or not isinstance(entry, dict)):
            continue
        clean = _qq_gap_default(0)
        clean["error_code"] = str(entry.get("error_code") or "")[:120]
        for field in ("first_seen", "attempts", "last_attempt", "next_retry",
                      "ack_until", "acknowledged_at"):
            if entry.get(field) is not None:
                try:
                    clean[field] = int(entry[field])
                except (TypeError, ValueError):
                    pass
        clean["attempts"] = max(0, clean["attempts"])
        result[token] = clean
    return result


def read_qq_gap_entries(store, sid):
    """Return gap rows merged with metadata, or None for a damaged ledger."""

    gaps = read_qq_gaps(store, sid)
    if gaps is None:
        return None
    meta = read_qq_gap_meta(store, sid)
    return {token: {**_qq_gap_default(ts), **meta.get(token, {}), "ts": ts}
            for token, ts in gaps.items()}


def acknowledge_qq_gap(store, sid, token, now_ts=None, days=7):
    """Acknowledge one gap for a limited time without removing its marker."""

    gaps = read_qq_gaps(store, sid)
    if gaps is None or token not in gaps:
        return False
    now_ts = int(time.time()) if now_ts is None else int(now_ts)
    meta = read_qq_gap_meta(store, sid)
    entry = {**_qq_gap_default(gaps[token], now_ts), **meta.get(token, {})}
    entry["acknowledged_at"] = now_ts
    entry["ack_until"] = now_ts + int(days) * 86400
    meta[token] = entry
    store.set_meta(f"qq_gap_meta:{sid}", json.dumps(meta, ensure_ascii=False))
    return True


def qq_needs_review(store, source):
    return (source["source"] == "qq" and source["enabled"] and
            ((source.get("state") or {}).get("status") == "error" or
             read_qq_gaps(store, source["id"]) != {}))


class AttemptCache:
    """Retain validated batches for this source until its retry finishes."""
    make_key = staticmethod(ResponseCache.make_key)

    def __init__(self, persistent):
        self.persistent = persistent
        self.valid = {}

    def get(self, key):
        if key in self.valid:
            return self.valid[key]
        return self.persistent.get(key) if self.persistent else None

    def put(self, key, *, completion):
        self.valid[key] = {"content": completion.content}
        if self.persistent:
            self.persistent.put(key, completion=completion)


class Extractor(Protocol):
    def complete(self, system_prompt: str, user_prompt: str): ...


@dataclass
class SourceSyncSummary:
    source_id: int
    conversation_name: str
    ok: bool
    new_messages: int = 0
    fetched_messages: int = 0
    analyzed_messages: int = 0
    created: int = 0
    updated: int = 0
    batches: int = 0
    batches_succeeded: int = 0
    batches_cached: int = 0
    total_tokens: int = 0
    error_code: str | None = None
    error_message: str | None = None
    warning: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, default))
        return value if 0 <= value <= 31*86400 else default
    except (TypeError, ValueError):
        return default


class SyncService:
    def __init__(
        self,
        store: Store,
        *,
        profile_path: str | Path,
        settings: Settings,
        exporter: ChatlogKeeper | None = None,
        extractor: Extractor | None = None,
        cache: ResponseCache | None = None,
        overlap_seconds: int | None = None,
        initial_lookback_seconds: int | None = None,
        context_messages: int = 20,
        context_max_age_seconds: int = 6 * 3600,
        max_messages: int = 120,
        max_chars: int = 24_000,
        overlap_messages: int = 6,
        now_func: Callable[[], float] = time.time,
    ):
        self.store = store
        self.profile_path = Path(profile_path)
        self.settings = settings
        self.exporter = exporter or ChatlogKeeper()
        self.extractor = extractor or DeepSeekClient(settings)
        if cache is not None:
            self.cache = cache
        elif settings.cache_enabled:
            self.cache = ResponseCache(settings.cache_dir)
        else:
            self.cache = None
        self.overlap_seconds = (
            overlap_seconds
            if overlap_seconds is not None
            else _env_int("NOTICE_SYNC_OVERLAP_SECONDS", 120)
        )
        self.initial_lookback_seconds = (
            initial_lookback_seconds
            if initial_lookback_seconds is not None
            else _env_int("NOTICE_INITIAL_LOOKBACK_SECONDS", 24 * 3600)
        )
        self.context_messages = context_messages
        self.context_max_age_seconds = context_max_age_seconds
        self.max_messages = max_messages
        self.max_chars = max_chars
        self.overlap_messages = overlap_messages
        self.now_func = now_func
        self._cycle_error = None
        self._retry_enabled = False
        self._in_cycle = False
        self._force_qq_gap_retry = False

    def apply_settings(self, settings: Settings) -> None:
        """Use freshly saved model settings for the next call/cycle."""

        self.settings = settings
        if isinstance(self.extractor, DeepSeekClient):
            # DeepSeekClient captured the Settings object at construction.
            # Updating only self.settings left the worker on the old key/model.
            self.extractor.settings = settings

    def _error(
        self,
        source: dict[str, Any],
        code: str,
        message: str,
        *,
        created: int = 0,
        updated: int = 0,
        usage: dict[str, int] | None = None,
        batch_count: int = 0,
        succeeded: int = 0,
        cached: int = 0,
        fetched: int = 0,
        new_messages: int = 0,
        error_count: int = 0,
    ) -> SourceSyncSummary:
        import logging
        if getattr(self,"log",None):
            self.log.emit(source,code,fetched=fetched,batches=batch_count,trace=self.log.trace.get(source["id"],{}).get("diagnostic",{}))
        logging.warning("sync_failed source_id=%d code=%s fetched=%d batches=%d", int(source["id"]), code, fetched, batch_count)
        if self._in_cycle and code in {"ai_balance","ai_auth","ai_rate_limit","ai_timeout","ai_network","ai_upstream","ai_request","ai_not_found"}:
            self._cycle_error = (code, message)
        self.store.record_source_error(int(source["id"]), code, message)
        if is_visual(source):
            sid = int(source["id"])
            info = coverage.load(self.store, sid)
            info["status"] = "failed"
            info["failures"] = info.get("failures",0)+1
            self.store.set_meta(f"visual_coverage:{sid}", json.dumps(info, ensure_ascii=False))
        # A saved extraction's usage is booked once, when its tasks commit.
        if usage and batch_count and not (code == "storage_error" and self.store.get_meta(f"analysis:{source['id']}")):
            self.store.record_usage(
                source_id=int(source["id"]),
                usage=usage,
                batch_count=batch_count,
                batches_succeeded=succeeded,
                batches_cached=cached,
                error_count=error_count,
            )
        return SourceSyncSummary(
            source_id=int(source["id"]),
            conversation_name=str(source.get("conversation_name") or ""),
            ok=False,
            new_messages=new_messages,
            fetched_messages=fetched,
            created=created,
            updated=updated,
            batches=batch_count,
            batches_succeeded=succeeded,
            batches_cached=cached,
            total_tokens=int((usage or {}).get("total_tokens") or 0),
            error_code=code,
            error_message=message[:600],
        )

    def sync_source(self, source: dict[str, Any]) -> SourceSyncSummary:
        source_id = int(source["id"])
        now_ts = float(self.now_func())
        state = source.get("state") or {}
        last_until = state.get("last_until")
        until = int(now_ts)
        if last_until is not None:
            if until < last_until:
                return self._error(source, "clock_rollback", "系统时钟早于已同步时间，请核对本机时间")
            since = int(max(0.0, float(last_until) - max(0, self.overlap_seconds)))
        else:
            # Pin the first backfill boundary across outages and daemon restarts.
            since = self.store.initial_since(source_id, max(0, until - max(1, self.initial_lookback_seconds)))
            if since > until:
                return self._error(source, "clock_rollback", "系统时钟早于首次回填起点")

        try:
            if isinstance(self.exporter,ChatlogKeeper) and self._in_cycle:
                self.exporter.timeout=min(self._export_timeout, max(1,self._deadline-time.monotonic()))
            loaded = self.exporter.receive_once(
                source=str(source["source"]),
                account_id=str(source["account_id"]),
                conversation_type=str(source["conversation_type"]),
                conversation_id=str(source["conversation_id"]),
                since=since,
                until=until,
            )
        except ExporterError as exc:
            return self._error(source, exc.code, exc.message)
        except Exception as exc:  # exporter subprocess bugs must not kill the daemon
            return self._error(source, "exporter_internal", f"导出器内部错误：{type(exc).__name__}")

        if source["source"] == "qq":
            return self._process_qq(source, loaded, since, until)
        return self._sync_loaded_source(source, loaded, until=until)

    def _process_qq(self, source, loaded, since, until):
        """Retry at most one earlier second per sync without blocking new messages."""
        key = f"qq_gaps:{source['id']}"
        gaps = read_qq_gaps(self.store, source["id"])
        if gaps is None:
            return self._error(source, "qq_gap_data", "QQ 回查清单格式异常，保留原进度，请检查备份")
        meta_key = f"qq_gap_meta:{source['id']}"
        meta = read_qq_gap_meta(self.store, source["id"])
        now = int(until)
        for token, ts in gaps.items():
            meta.setdefault(token, _qq_gap_default(ts, now))
        # Preserve a gap until its exact source locator becomes readable. An empty
        # historical window may simply mean that local chat history was removed.
        def observe(window):
            if window:
                incoming = getattr(window, "gaps", {}) or {}
                reasons = getattr(window, "gap_reasons", {}) or {}
                for token, ts in incoming.items():
                    gaps[token] = int(ts)
                    entry = meta.setdefault(token, _qq_gap_default(int(ts), now))
                    if not entry.get("error_code") and reasons.get(token):
                        entry["error_code"] = str(reasons[token])[:120]
                for entry in window.envelopes:
                    if entry.record.get("source_offset"):
                        token = locator(entry.record)
                        if gaps.get(token) == int(entry.record["ts"]):
                            gaps.pop(token, None)
                            meta.pop(token, None)

        observe(loaded)
        force = bool(getattr(self, "_force_qq_gap_retry", False))
        eligible = []
        for token, ts in gaps.items():
            if ts >= since:
                continue
            entry = meta.setdefault(token, _qq_gap_default(ts, now))
            if int(entry.get("ack_until") or 0) > now:
                continue
            if not force and int(entry.get("next_retry") or 0) > now:
                continue
            eligible.append((ts, token))
        old = min(eligible)[0] if eligible else None
        if old is not None and (not self._in_cycle or self._deadline - time.monotonic() > 6):
            wanted = {token for token,ts in gaps.items() if ts == old}
            check = None
            attempted = False
            original = getattr(self.exporter, "timeout", None)
            try:
                if isinstance(self.exporter, ChatlogKeeper):
                    self.exporter.timeout = min(original, 5)
                attempted = True
                check = self.exporter.receive_once(
                    source="qq", account_id=str(source["account_id"]),
                    conversation_type=source["conversation_type"],
                    conversation_id=str(source["conversation_id"]), since=old, until=old+1)
                if check:
                    # Ignore unrelated records sharing a second with the damaged row.
                    matches = [e for e in check.envelopes if e.record.get("source_offset")
                               and locator(e.record) in wanted and int(e.record["ts"]) == old]
                    if hasattr(check, "gaps"):
                        # Keep any *new* unreadable markers observed in this
                        # recheck window; observe(check) below must not lose
                        # them just because we filtered the readable rows.
                        check = replace(check, envelopes=matches, message_events=len(matches))
                    else:
                        check = LoadedInput(matches, "ndjson", len(matches), 0, "qq")
            except Exception as exc:
                check = None
                if getattr(self,"log",None):
                    self.log.emit(source, "qq_recheck", cause=exc.code if isinstance(exc, ExporterError) else type(exc).__name__)
            finally:
                if isinstance(self.exporter, ChatlogKeeper):
                    self.exporter.timeout = original
            observe(check)
            if attempted:
                # A failed or empty recheck backs off; a manual "仅补读异常
                # QQ 群" bypasses the wait but never a human acknowledgement.
                for token in wanted:
                    if token not in gaps:
                        continue
                    entry = meta.setdefault(token, _qq_gap_default(gaps[token], now))
                    entry["attempts"] = int(entry.get("attempts") or 0) + 1
                    entry["last_attempt"] = now
                    entry["next_retry"] = now + _gap_backoff(entry["attempts"])
            if check and check.envelopes:
                if loaded:
                    loaded = replace(loaded, envelopes=check.envelopes + loaded.envelopes,
                                     message_events=check.message_events + loaded.message_events)
                else:
                    loaded = check
            # Rotate unresolved seconds so a permanent failure cannot starve others.
            for token in [k for k,v in gaps.items() if v == old]:
                gaps[token] = gaps.pop(token)
        warning = None
        if gaps:
            warning = f"QQ 有 {len(gaps)} 条记录无法解码，已保留位置待回查"
            acknowledged = sum(
                1 for token in gaps
                if int((meta.get(token) or {}).get("ack_until") or 0) > now
            )
            if acknowledged:
                warning += f"（{acknowledged} 条已人工确认，暂停回查）"
            if getattr(self,"log",None):
                self.log.emit(source, "qq_gap", count=len(gaps))
        meta = {token: meta[token] for token in gaps if token in meta}
        return self._sync_loaded_source(source, loaded, until=until,
                                        meta_updates={key: json.dumps(gaps),
                                                      meta_key: json.dumps(meta, ensure_ascii=False)},
                                        warning=warning)

    def _sync_loaded_source(
        self,
        source: dict[str, Any],
        loaded: Any,
        *,
        until: float | int,
        meta_updates: dict[str, str] | None = None,
        warning: str | None = None,
    ) -> SourceSyncSummary:
        source_id = int(source["id"])
        unresolved: list[Any] = []
        try:
            if loaded is None:
                messages = []
            else:
                messages, unresolved, _ingest_stats = normalize_records(
                    loaded, include_direct=True, conversation_filters=[]
                )
                messages = [
                    replace(message, conversation_name=str(source["conversation_name"]))
                    for message in messages
                    if message.conversation_id == str(source["conversation_id"])
                    and message.source == str(source["source"])
                ]
                unresolved = [
                    record
                    for record in unresolved
                    if record.conversation_id == str(source["conversation_id"])
                ]
        except Exception as exc:
            return self._error(source, "invalid_output", f"导出结果无法解析：{type(exc).__name__}")

        fetched = len(messages)
        try:
            if unresolved:
                self.store.ingest_unresolved(source_id, unresolved)
            new_count = self.store.ingest_messages(source_id, messages) if messages else 0
            pending = self.store.get_pending_messages(source_id)
            total=len(loaded.envelopes) if loaded else 0
            duplicate=_ingest_stats.duplicate_messages if loaded else 0
            self.store.set_meta(f"window:{source_id}",json.dumps(dict(at=now_iso(),total=total,new=new_count,
                duplicates=fetched-new_count+duplicate,media=len(unresolved),
                filtered=total-fetched-len(unresolved)-duplicate)))
        except Exception as exc:
            return self._error(
                source, "storage_error", f"消息写入本地数据库失败：{type(exc).__name__}",
                fetched=fetched,
            )

        if not pending:
            try:
                self.store.commit_success(
                    source_id=source_id,
                    until=float(until),
                    analyzed_message_ids=[],
                    tasks=[],
                    usage={},
                    batch_count=0,
                    batches_succeeded=0,
                    batches_cached=0,
                    new_count=new_count,
                    meta_updates=meta_updates,
                )
            except Exception as exc:
                return self._error(
                    source, "storage_error", f"更新同步进度失败：{type(exc).__name__}",
                    fetched=fetched, new_messages=new_count,
                )
            return SourceSyncSummary(
                source_id=source_id,
                conversation_name=str(source.get("conversation_name") or ""),
                ok=True,
                new_messages=new_count,
                fetched_messages=fetched,
                warning=warning,
            )

        cache = AttemptCache(self.cache) if self._in_cycle and self._retry_enabled else self.cache
        args = (source, pending, fetched, new_count, until, meta_updates, warning, cache)
        result = self._analyze_pending(*args)
        if self._in_cycle and not result.ok and result.error_code in RETRY_ANALYSIS:
            self._pending_retry[source_id] = args
        return result

    def _analyze_pending(self, source, pending, fetched, new_count, until, meta_updates, warning, cache):
        source_id = int(source["id"])
        try:
            profile = load_profile(self.profile_path)
        except ProfileError as exc:
            return self._error(
                source, "profile_invalid", str(exc), fetched=fetched, new_messages=new_count
            )

        context = self.store.get_context_messages(
            source_id,
            pending[0].ts,
            limit=self.context_messages,
            max_age_seconds=float(self.context_max_age_seconds),
        )
        analysis_messages = [*context, *pending]
        if self._cycle_error and not self.store.get_meta(f"analysis:{source_id}"):
            code, message = self._cycle_error
            return self._error(source, code, message, fetched=fetched, new_messages=new_count)
        try:
            run = safety.analyze(self.store, source_id, run_extraction,
                analysis_messages,
                profile,
                self.extractor,
                model=self.settings.model,
                cache=cache,
                max_messages=self.max_messages,
                max_chars=self.max_chars,
                overlap_messages=self.overlap_messages,
            )
        except DeepSeekAuthError as exc:
            return self._error(
                source, "ai_auth", str(exc), fetched=fetched, new_messages=new_count
            )
        except DeepSeekError as exc:
            return self._error(
                source, getattr(exc, "code", None) or "ai_error", str(exc),
                fetched=fetched, new_messages=new_count
            )
        except Exception as exc:
            return self._error(
                source,
                "ai_error",
                f"模型处理异常：{type(exc).__name__}",
                fetched=fetched,
                new_messages=new_count,
            )

        if run.errors:
            first = run.errors[0]
            kind = str(first.get("kind") or "ai_error")
            message = str(first.get("message") or kind)
            return self._error(
                source,
                f"ai_{kind}",
                f"AI 批次有 {len(run.errors)} 处问题：{message}",
                usage=run.usage,
                batch_count=run.batch_count,
                succeeded=run.batches_succeeded,
                cached=run.batches_cached,
                fetched=fetched,
                new_messages=new_count,
                error_count=len(run.errors),
            )

        pending_ids = [message.id for message in pending]
        try:
            outcome = self.store.commit_success(
                source_id=source_id,
                until=float(until),
                analyzed_message_ids=pending_ids,
                tasks=safety.checkpoint(self.store, source_id, analysis_messages, profile, self.settings.model, run, pending),
                usage=run.usage,
                batch_count=run.batch_count,
                batches_succeeded=run.batches_succeeded,
                batches_cached=run.batches_cached,
                new_count=new_count,
                meta_updates=meta_updates,
            )
        except Exception as exc:
            return self._error(
                source,
                "storage_error",
                f"提交分析结果失败：{type(exc).__name__}",
                fetched=fetched,
                new_messages=new_count,
                usage=run.usage,
                batch_count=run.batch_count,
                succeeded=run.batches_succeeded,
                cached=run.batches_cached,
            )

        return SourceSyncSummary(
            source_id=source_id,
            conversation_name=str(source.get("conversation_name") or ""),
            ok=True,
            new_messages=new_count,
            fetched_messages=fetched,
            analyzed_messages=len(pending_ids),
            created=int(outcome["created"]),
            updated=int(outcome["updated"]),
            batches=run.batch_count,
            batches_succeeded=run.batches_succeeded,
            batches_cached=run.batches_cached,
            total_tokens=int(run.usage.get("total_tokens") or 0),
            warning=warning,
        )

    def capture_visual_source(
        self,
        source: dict[str, Any],
        screen: Any,
        *,
        now_ts: float | None = None,
        progress: Callable[[str], None] | None = None,
        recheck: bool = False,
    ) -> dict[str, Any]:
        """Read one group into memory. A manual recheck revisits recent history."""

        if not is_visual(source):
            raise VisualError("来源类型不是微信视觉来源", "visual_source_mismatch")
        if now_ts is None:
            now_ts = float(self.now_func())
        now = datetime.fromtimestamp(now_ts, SHANGHAI)
        source_id = int(source["id"])
        anchor = load_anchor(self.store, source_id)
        anchor_context = load_anchor_context(self.store, source_id)
        checkpoint = safety.load_read_checkpoint(self.store, source) if not recheck else None
        def save_checkpoint(snapshot):
            safety.save_read_checkpoint(self.store, source, snapshot)
        report = {}
        if getattr(self,"log",None):
            self.log.trace[source_id]=report
        started = time.monotonic()
        try:
            loaded, new_anchor, warnings = read_visual_group(
                screen, source, [] if recheck else anchor, now, progress=progress, report=report,
                anchor_context=None if recheck else anchor_context,
                checkpoint=None if recheck else checkpoint,
                save_checkpoint=None if recheck else save_checkpoint,
            )
        except Interrupted as exc:
            report.setdefault("diagnostic", {})["stop"] = exc.cause
            raise
        except VisualError as exc:
            # Keep only fixed branch identifiers. The display error may include OCR text.
            reason = exc.search_reason
            if exc.code == "visual_group_not_found" and type(reason) is str and reason in {
                "multiple_rows", "ambiguous_suffix", "scale_conflict",
                "second_missing", "frame_disagreement", "no_candidate",
            }:
                report.setdefault("diagnostic", {})["search_reason"] = reason
            raise
        finally:
            report.setdefault("diagnostic", {})["read_ms"] = round((time.monotonic()-started)*1000)
            if report.get("checkpoint") == "discarded":
                safety.clear_read_checkpoint(self.store, source_id)
        if not recheck:
            safety.clear_read_checkpoint(self.store, source_id)
        if "diagnostic" in report:
            report["diagnostic"]["stage"] = "处理采集结果"
        if recheck:
            # Prioritize suspect segments. Do not re-submit unrelated, potentially
            # changed OCR from a whole week or advance the incremental cursor.
            picked = coverage.select_recheck(loaded.envelopes, coverage.load(self.store, source_id), report)
            loaded = replace(loaded, envelopes=picked, message_events=len(picked))
        return {
            "recheck": recheck,
            "report": report,
            "loaded": loaded,
            "anchor": new_anchor,
            "warning": warnings,
            "until": float(now_ts),
        }

    def _commit_captured_visual(
        self, source: dict[str, Any], captured: dict[str, Any]
    ) -> SourceSyncSummary:
        source_id = int(source["id"])
        recheck = captured.get("recheck", False)
        meta = {f"visual_coverage:{source_id}": coverage.finish(
            self.store, source_id, captured.get("report", {}), captured.get("warning", ""),
            recheck=recheck,
        )}
        details = json.loads(meta[f"visual_coverage:{source_id}"])
        prev = coverage.load(self.store,source_id)
        details["restored"] = bool(captured.get("restored"))
        details["lag"] = details["restored"] or (recheck and prev.get("lag",False))
        details["captured_at"] = (prev.get("captured_at") if recheck else
                                  datetime.fromtimestamp(captured["until"],SHANGHAI).isoformat(timespec="seconds"))
        details["message_at"] = prev.get("message_at")
        details["failures"] = 0
        if not recheck:
            stamps = [e.record.get("ts") for e in captured["loaded"].envelopes if e.record.get("ts")]
            if stamps:
                details["message_at"] = datetime.fromtimestamp(max(stamps),SHANGHAI).isoformat(timespec="seconds")
            if prev.get("lag") and not details["lag"] and not captured.get("warning"):
                details["warning"] = ""
        meta[f"visual_coverage:{source_id}"] = json.dumps(details,ensure_ascii=False)
        if not recheck:
            meta[f"visual_anchor:{source_id}"] = json.dumps(captured["anchor"], ensure_ascii=False)
            context = (captured.get("report") or {}).get("anchor_context")
            if context is not None:
                meta[f"visual_anchor_context:{source_id}"] = json.dumps(context, ensure_ascii=False)
        return self._sync_loaded_source(
            source,
            captured["loaded"],
            until=((source.get("state") or {}).get("last_until") or 0) if recheck else float(captured["until"]),
            meta_updates=meta,
            warning=captured.get("warning") or None,
        )

    def sync_visual_source(
        self,
        source: dict[str, Any],
        screen: Any,
        *,
        now_ts: float | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> SourceSyncSummary:
        """Read and analyze one whitened group through the page/OCR screen.

        The anchor is stored in the same SQLite transaction as the task commit.
        If reading or analysis fails, the old anchor remains, so the next
        manual/logon attempt reads the same window again and deduplicates by
        stable message ids.  The batch sync path uses capture-first below so
        model time never delays the next screen action or counts as an
        interruption.
        """

        try:
            captured = self.capture_visual_source(
                source, screen, now_ts=now_ts, progress=progress
            )
        except VisualError as exc:
            return self._error(source, exc.code, str(exc))
        except Exception as exc:
            return self._error(source, "visual_internal", f"微信视觉采集异常：{type(exc).__name__}")
        return self._commit_captured_visual(source, captured)

    def sync_all(self, **kwargs):
        from .sync_log import Log
        mode = kwargs.get("scope", "all")
        if mode == "all" and not kwargs.get("include_qq", True):
            mode = "wechat"
        log = self.log = Log(self.store.path, mode)
        self._pending_retry = {}
        self._retried = set()
        try:
            results=self._logged_cycle(**kwargs)
            for r in results:
                if r.ok or r.source_id not in log.errors:
                    source=self.store.get_source(r.source_id)
                    log.emit(source,"ok" if r.ok else r.error_code or "sync_internal",fetched=r.fetched_messages,trace=log.trace.get(r.source_id,{}).get("diagnostic",{}))
            log.emit(None,"ok" if all(r.ok for r in results) else "partial",groups=len(results))
            return results
        except BaseException as exc:
            log.emit(None, "low_disk" if isinstance(exc, OSError) and "磁盘空间不足" in str(exc) else "sync_internal", exception=type(exc).__name__)
            raise
        finally:
            self._pending_retry.clear()
            self.log=None

    def _logged_cycle(
        self,
        *,
        include_qq: bool = True,
        scope: str = "all",
        retry_failed: bool = True,
        visual_screen_factory: Callable[[], Any] | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> list[SourceSyncSummary]:
        """Sync enabled sources once.

        QQ / legacy exporter sources use ``sync_source``.  Visual WeChat
        sources require one lazily-created desktop screen per cycle; a single
        interruption stops the remaining visual groups without touching the
        ones already committed.  No caller here ever schedules another cycle.
        """

        import shutil
        if Path(self.store.path).is_file() and shutil.disk_usage(Path(self.store.path).parent).free < 128*1024**2:
            raise OSError("磁盘空间不足，停止本轮同步")
        enabled = self.store.list_sources(enabled_only=True)
        if scope == "qq_review":
            enabled = [s for s in enabled if include_qq and qq_needs_review(self.store, s)]
        elif scope == "reanalyze":
            # Only re-run pending analysis from saved captures; never open
            # WeChat again for groups that were already read successfully.
            enabled = [s for s in enabled if is_visual(s) and safety.has_capture(self.store, s)]
        elif scope != "all" or not include_qq:
            enabled = [s for s in enabled if is_visual(s) and
                       coverage.selected(self.store, s, scope if scope != "all" else "wechat")]
        mode = "wechat" if scope == "all" and not include_qq else scope
        self._cycle_error = None
        self._in_cycle = True
        self._force_qq_gap_retry = scope == "qq_review"
        self._deadline=time.monotonic()+600
        if isinstance(self.exporter,ChatlogKeeper):
            self._export_timeout=self.exporter.timeout
        if isinstance(self.extractor,DeepSeekClient):
            self.extractor.deadline=self._deadline
        try:
            self._retry_enabled = retry_failed
            with briefing.cycle(self.store, enabled, mode, now_iso) as stats:
                results = self._sync_selected(enabled, include_qq, mode, visual_screen_factory, progress)
                if retry_failed:
                    self._retry_background(results, enabled, progress)
                if self._retried:
                    stats["retried"] = len(self._retried)
                    stats["recovered"] = sum(r.ok and r.source_id in self._retried for r in results)
                return results
        finally:
            self._in_cycle = False
            self._force_qq_gap_retry = False
            if isinstance(self.exporter,ChatlogKeeper):
                self.exporter.timeout=self._export_timeout
            if isinstance(self.extractor,DeepSeekClient):
                self.extractor.deadline=None
            self._cycle_error = None

    def _begin_retry(self, source):
        sid = source["id"]
        if sid in self._retried or time.monotonic() >= self._deadline:
            return False
        current = self.store.get_source(sid)
        if not current or not current["enabled"] or safety.identity(current) != safety.identity(source):
            return False
        self._retried.add(sid)
        self.log.second.add(sid)
        self.log.emit(source, "retry")
        return True

    def _retry_background(self, results, enabled, progress):
        sources = {s["id"]: s for s in enabled}
        if self._cycle_error and self._cycle_error[0] in RETRY_ANALYSIS:
            self._cycle_error = None
        for index, result in enumerate(results):
            sid = result.source_id
            if result.ok or sid in self._retried:
                continue
            args = self._pending_retry.get(sid)
            if args and self._cycle_error:
                continue
            if not args and result.error_code not in RETRY_EXPORT:
                continue
            source = sources[sid]
            if not self._begin_retry(source):
                continue
            if progress:
                progress(f"第二轮 · 仅重试失败的{'分析' if args else '导出'} · {result.conversation_name}")
            try:
                results[index] = self._analyze_pending(*args) if args else self.sync_source(source)
            except Exception as exc:
                results[index] = self._error(source, "sync_internal", f"补同步失败（{type(exc).__name__}）")

    def _sync_selected(self, enabled, include_qq, scope, visual_screen_factory, progress):
        order = {int(source["id"]): index for index, source in enumerate(enabled)}
        summaries: list[SourceSyncSummary] = []
        visual_sources: list[dict[str, Any]] = []

        # Non-visual sources (QQ) are independent of the desktop and can be
        # processed first. Visual sources are only captured here; they are
        # analyzed after the screen is released.
        for source in enabled:
            if not include_qq and source["source"] == "qq":
                continue
            try:
                current = self.store.get_source(source["id"])
                if not current or not current["enabled"]:
                    continue
                if time.monotonic()>=self._deadline:
                    summaries.append(self._error(current,"cycle_timeout","本轮时间已用完，请手动补读"))
                    continue
                if is_visual(current):
                    visual_sources.append(current)
                    continue
                summaries.append(self.sync_source(current))
            except Exception as exc:
                # Even a failure while recording a source error must not starve later groups.
                summaries.append(SourceSyncSummary(
                    source_id=source["id"], conversation_name=source["conversation_name"],
                    ok=False, error_code="sync_internal",
                    error_message=f"同步失败（{type(exc).__name__}），同步进度已保留",
                ))

        captures: list[tuple[dict[str, Any], dict[str, Any]]] = []
        fresh = []
        for current in visual_sources:
            try:
                if scope.startswith("current:") and safety.has_capture(self.store, current):
                    summaries.append(self._error(current, "capture_recovery", "此群有尚未分析的缓存，请先完成分析"))
                    continue
                saved = safety.resume(self.store, current, scope == "suspect")
                if saved:
                    captures.append((current, saved))
                elif scope == "reanalyze":
                    summaries.append(self._error(current, "capture_recovery", "缓存已失效，请手动同步微信"))
                else:
                    fresh.append(current)
            except Exception as exc:
                summaries.append(self._error(current,"capture_recovery", "未提交的微信记录需按原模式恢复，请检查群配置和同步模式"))
        visual_sources = fresh
        if visual_sources:
            # ---- Capture phase: the only phase that touches the desktop ----
            visual_screen = None
            visual_aborted = False
            try:
                if visual_screen_factory is None:
                    summaries.append(self._error(
                        visual_sources[0], "visual_unavailable", "微信视觉采集器未配置，无法读取微信群"
                    ))
                    visual_aborted = True
                else:
                    try:
                        visual_screen = visual_screen_factory()
                    except VisualError as exc:
                        summaries.append(self._error(visual_sources[0], exc.code, str(exc)))
                        visual_aborted = True
                    except Exception as exc:
                        summaries.append(self._error(
                            visual_sources[0], "visual_unavailable",
                            f"无法连接微信桌面采集器：{type(exc).__name__}",
                        ))
                        visual_aborted = True
                if visual_screen is not None:
                    if scope.startswith("current:"):
                        visual_screen.current_only = True
                    if scope == "suspect":
                        visual_screen.enhanced_read = True
                    report_group = getattr(visual_screen, "set_reading_progress", None)
                    if callable(report_group):
                        theme = self.store.get_meta("wechat_reading_theme", "rhine")
                    queue = visual_sources
                    for second in (False, True):
                        label = "第二轮 · 微信补读" if second else "微信"
                        if second:
                            if visual_aborted or not self._retry_enabled or scope.startswith("current:"):
                                break
                            failed = {r.source_id: r for r in summaries if r.error_code in RETRY_CAPTURE}
                            queue = [s for s in visual_sources if s["id"] in failed]
                        for number, current in enumerate(queue, 1):
                            if visual_aborted or time.monotonic()>=self._deadline:
                                break
                            if second:
                                if not self._begin_retry(current):
                                    continue
                                summaries.remove(failed[current["id"]])
                            if progress is not None:
                                progress(f"{label} {number}/{len(queue)} · {current['conversation_name']}（请勿操作鼠标键盘）")
                            try:
                                if hasattr(visual_screen,"cycle_deadline"):
                                    visual_screen.cycle_deadline = self._deadline
                                if callable(report_group):
                                    report_group(theme, number, len(queue), second)
                                captured = self.capture_visual_source(
                                    current, visual_screen, recheck=scope == "suspect",
                                    progress=(lambda text: progress(f"{label} {number}/{len(queue)} · {text.strip()}"))
                                    if progress else None,
                                )
                                safety.save_capture(self.store, current, captured)
                            except VisualError as exc:
                                summaries.append(self._error(current, exc.code, str(exc)))
                                if exc.code in VISUAL_ABORT_CODES:
                                    visual_aborted = True
                            except Exception as exc:
                                summaries.append(self._error(
                                    current, "visual_internal", f"微信视觉采集异常：{type(exc).__name__}"
                                ))
                                visual_aborted = True
                            else:
                                captures.append((current, captured))
            finally:
                if visual_screen is not None:
                    try:
                        visual_screen.close()
                    except Exception:
                        pass

        # ---- Analysis phase: no screen or input is used beyond this point ----
        if captures and progress is not None:
            progress("微信窗口读取结束：微信读取成功，等待 AI 分析；现在可以操作鼠标键盘。")
        for current, captured in captures:
            try:
                summaries.append(self._commit_captured_visual(current, captured))
            except Exception as exc:
                summaries.append(self._error(
                    current, "sync_internal", f"视觉结果分析失败：{type(exc).__name__}"
                ))
        reported = {result.source_id for result in summaries}
        for item in visual_sources:
            if item["id"] not in reported:
                summaries.append(SourceSyncSummary(
                    source_id=item["id"], conversation_name=item["conversation_name"],
                    ok=False, error_code="visual_unread", error_message="读取中断，本轮未读取",
                ))
        summaries.sort(key=lambda item: order.get(item.source_id, 10**9))
        return summaries
