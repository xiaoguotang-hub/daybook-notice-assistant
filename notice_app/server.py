"""Local-only HTTP API and static dashboard server."""
from __future__ import annotations

import json
import hashlib
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, time as dt_time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from notice_parser.client import DeepSeekClient, DeepSeekError
from notice_parser.config import ConfigError, Settings, save_env_updates
from notice_parser.output import FLAG_LABELS
from notice_parser.profiles import (
    ProfileError,
    load_profile,
    profile_fields_for_edit,
    save_profile,
    update_profile_fields,
)
from notice_parser.providers import (
    ProviderError,
    fetch_provider_balance,
    get_provider,
    list_provider_models,
    normalize_base_url,
    provider_options,
)
from .paths import resource_root

from . import __version__, autostart, briefing, coverage, daily_instances, desktop_preferences, event_prep, notice_changes, provider_profiles, reminders
from .backup import BACKUP_NAME_RE, backup_dir_for, create_backup, list_backups
from .editing import EditInterpretationError, MAX_EDIT_TEXT, parse_time_instruction
from .insights import build_capacity, find_habit_suggestions, plan_details
from . import categories
from .manual import MAX_MANUAL_TEXT, parse_manual_text
from .recurrence import first_occurrence_date, format_recurrence, normalize_recurrence, with_series
from .runtime import RuntimeState
from .store import (
    SHANGHAI,
    EditUndoConflict,
    Store,
    clamp_snooze_until,
    current_plan_period,
    now_iso,
    snooze_limit,
)
from .visual import group_row, is_visual


LOG = logging.getLogger("notice_app.server")
WEB_DIR = resource_root() / "notice_app" / "web"

PLATFORM_LABELS = {"wechat": "微信", "qq": "QQ"}
SOURCE_STATUS_LABELS = {
    "new": "待首次同步",
    "ok": "已同步",
    "error": "同步异常",
}


@dataclass
class AppContext:
    store: Store
    runtime: RuntimeState
    settings: Settings
    profile_path: Path | None = None
    worker: Any | None = None
    autostart_info: dict[str, Any] | None = None
    # Test/demonstration seam for deterministic planner snapshots. Production
    # leaves this None and uses the live Asia/Shanghai clock.
    planner_now: datetime | None = None
    # Editable local .env path (production only).
    env_path: Path | None = None


def _parse_iso(value: str) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(SHANGHAI)


def _display_status(task: dict[str, Any]) -> str:
    if task["user_status"] != "open":
        return task["user_status"]
    if task["ai_status"] == "needs_review" and task.get("review_confirmed"):
        deadline = task.get("deadline")
        event = task.get("event_start")
        if isinstance(deadline, dict) and deadline.get("at"):
            return "must_do"
        if isinstance(event, dict) and event.get("at"):
            return "event"
    return task["ai_status"]


def _worker_unavailable_payload(runtime: Any) -> dict[str, Any]:
    """Explain why sync cannot run instead of telling a daemon user to use daemon."""
    snapshot = runtime.snapshot()
    if snapshot.get("phase") == "stopped" and snapshot.get("last_error"):
        return {"ok": False, "code": "config_error", "error": str(snapshot["last_error"])}
    if snapshot.get("phase") == "no_worker":
        return {
            "ok": False,
            "code": "worker_disabled",
            "error": "后台同步线程未启用：当前用 --no-worker 只开了网页（调试模式）。"
                     "请关闭这个窗口，双击 Start-Daybook.cmd（或运行 python -m notice_app daemon）重新启动。",
        }
    return {
        "ok": False,
        "code": "worker_unavailable",
        "error": "后台同步线程尚未就绪。请稍候重试；如持续出现，请用默认 daemon 模式重新启动。",
    }


def _requested_snooze_until(payload: dict[str, Any], now: datetime) -> datetime:
    """Read the user's requested snooze end from ``until`` or ``hours``.

    Short durations (minutes-scale ``hours``) are allowed; the protective
    clamping happens later against the task.  Copying the old ``or 24``
    default would turn an explicit ``hours: 0`` into a valid 24h request.
    """
    until_raw = payload.get("until")
    if until_raw is None:
        raw_hours = payload.get("hours")
        hours = 24.0 if raw_hours is None else float(raw_hours)
        if not (0 < hours <= 24 * 30):
            raise ValueError("稍后提醒时间超出范围")
        return now + timedelta(hours=hours)
    until = _parse_iso(str(until_raw))
    if until is None:
        raise ValueError("until 必须是带时区的 ISO 时间")
    if until > now + timedelta(days=30):
        raise ValueError("稍后提醒时间最多为 30 天后")
    return until


def serialize_task(task: dict[str, Any], now: datetime) -> dict[str, Any]:
    reasons = [
        FLAG_LABELS.get(str(flag), str(flag)) for flag in task.get("review_flags") or []
    ]
    snoozed_until = _parse_iso(task.get("snoozed_until") or "")
    plan = task.get("plan") or {}
    kind, period = current_plan_period(task, now)
    if kind == "segments":
        plan = {**plan, **(period or {"at": None, "minutes": 0})}
    elif kind == "study" and period is not None:
        # study.parts holds the individual periods; plan.minutes stays the
        # total preparation target.  Only the "next" start time is overridden.
        plan = {**plan, "at": period.get("at")}
    limit = snooze_limit(task, now)
    payload = {
        "id": task["id"],
        "display_status": _display_status(task),
        "ai_status": task["ai_status"],
        "ai_category": task["ai_category"],
        "title": task["title"],
        "action": task["action"],
        "steps": task["steps"],
        "deadline": task["deadline"],
        "plan": plan,
        "plan_info": plan_details(task),
        "event_start": task["event_start"],
        "relevance_reason": task["relevance_reason"],
        "confidence": task["confidence"],
        "review_flags": task["review_flags"],
        "review_reasons": reasons,
        "uncertainties": task["uncertainties"],
        "evidence": task["evidence"],
        "recurrence": task.get("recurrence"),
        "recurrence_label": format_recurrence(task.get("recurrence")),
        "user_status": task["user_status"],
        "review_confirmed": bool(task.get("review_confirmed")),
        "snoozed_until": task.get("snoozed_until"),
        "snooze_active": bool(snoozed_until and snoozed_until > now),
        "snooze_limit": limit.isoformat(timespec="seconds") if limit else None,
        "completed_at": task.get("completed_at"),
        "dismissed_at": task.get("dismissed_at"),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
        "last_seen_at": task["last_seen_at"],
    }
    if task.get("cleared_at"):
        payload["cleared_at"] = task["cleared_at"]
    if task.get("prep_limit"):
        # Read-only internal arrangement bound for linked preparation tasks;
        # it is not an official deadline (``deadline`` stays null).
        payload["prep_limit"] = task.get("prep_limit")
        payload["prep_limit_date_only"] = bool(task.get("prep_limit_date_only"))
        payload["prep_release"] = task.get("prep_release")
    return payload


def serialize_source(source: dict[str, Any]) -> dict[str, Any]:
    state = source.get("state") or {}
    status = str(state.get("status") or "new")
    visual = is_visual(source)
    return {
        "id": int(source["id"]),
        "platform": source["source"],
        "platform_label": "微信视觉" if visual else PLATFORM_LABELS.get(source["source"], source["source"]),
        "visual": visual,
        **({"group_number": source["conversation_id"]} if source["source"] == "qq" and source["conversation_type"] == "group" else {}),
        "conversation_name": source["conversation_name"],
        "conversation_type": source["conversation_type"],
        "enabled": bool(source["enabled"]),
        "status": status,
        "status_label": SOURCE_STATUS_LABELS.get(status, status),
        "last_until": state.get("last_until"),
        "last_attempt_at": state.get("last_attempt_at"),
        "last_success_at": state.get("last_success_at"),
        "error_code": state.get("error_code"),
        "error_message": state.get("error_message"),
        "last_new_messages": int(state.get("last_new_messages") or 0),
        "last_analyzed_messages": int(state.get("last_analyzed_messages") or 0),
    }


def _today_start_iso(now: datetime) -> str:
    start = datetime.combine(now.date(), dt_time.min, tzinfo=SHANGHAI)
    return start.isoformat(timespec="seconds")


def _prep_decision_payload(prep: dict[str, Any]) -> dict[str, Any]:
    """Structured 409 body: dismissing an event must ask about its prep first."""
    progress = ""
    if prep.get("done_minutes"):
        progress = f"，已完成 {prep.get('done_minutes')} 分钟"
    elif prep.get("planned_count"):
        progress = f"，已有 {prep.get('planned_count')} 份安排了个人计划"
    message = (
        f"原日程还有 {prep.get('count', 1)} 份未完成的提前准备"
        f"（{prep.get('title') or '提前准备'}{progress}）。"
        "请选择保留准备任务，或同时忽略准备任务；两种选择都保留已有进度。"
    )
    return {
        "ok": False,
        "error": message,
        "code": "prep_disposition_required",
        "prep": prep,
        "choices": [
            {"value": "keep", "label": "保留准备任务（进度保留，可继续安排）"},
            {"value": "dismiss", "label": "同时忽略准备任务（进度保留，可恢复）"},
        ],
    }


def build_state(ctx: AppContext, *, include_history: bool = True) -> dict[str, Any]:
    now = datetime.now(SHANGHAI)
    try:
        profile_list, active_profile = provider_profiles.directory(ctx.store, ctx.settings)
    except Exception:
        LOG.exception("provider profiles state failed")
        profile_list, active_profile = [], ""
    try:
        daily_instances.ensure_daily_occurrences(ctx.store, now=now)
    except Exception:
        LOG.exception("daily occurrence materialization failed")
    raw_tasks = ctx.store.list_tasks()
    try:
        from .planner import snapshot as planner_snapshot

        planner_snapshot.attach_prep_bounds(
            ctx.store, raw_tasks, now=int(now.timestamp() // 60)
        )
    except Exception:
        LOG.exception("attaching preparation bounds failed")
    tasks = [serialize_task(task, now) for task in raw_tasks]
    event_prep.decorate_tasks(ctx.store, tasks, now)
    categories.decorate(ctx.store, tasks)
    try:
        from .planner.study import decorate_tasks as decorate_study_credits
        decorate_study_credits(ctx.store, tasks, now)
    except Exception:
        LOG.exception("study credit decoration failed")
    # Paused/ended series, occurrences past the inclusive end date, and prep
    # occurrences past the linked event's cap are hidden from active views
    # (never deleted; the recurrence flags survive so undo can restore them).
    # Keep the full list in ``tasks`` for the series-management banners.
    daily_instances.annotate_series_state(ctx.store, tasks, now=now)
    # If an event's linked preparation points at an occurrence hidden by a
    # paused/ended/bounded series, re-point it to the earliest still-visible
    # occurrence; if none is visible, flag it so the card doesn't offer a dead
    # "view task" link (the banner still lets the user resume/restore).
    cleared_ids = {task["id"] for task in tasks if task.get("cleared_at")}
    hidden_ids = {str(task.get("id")) for task in tasks if task.get("series_hidden")} | cleared_ids
    for event_task in tasks:
        parent = event_task.get("prep_for")
        if parent and parent.get("event_id") in cleared_ids:
            parent["title"] = "已完成的日程"
        link = event_task.get("prep_link")
        if not isinstance(link, dict):
            continue
        link["series_hidden"] = str(link.get("task_id") or "") in hidden_ids
        if not link["series_hidden"]:
            continue
        candidates = [
            item for item in tasks
            if isinstance(item.get("prep_for"), dict)
            and str(item["prep_for"].get("event_id") or "") == str(event_task.get("id"))
            and not item.get("series_hidden")
            and item.get("user_status") == "open"
        ]
        if candidates:
            prep = min(candidates, key=lambda item: (
                str((item.get("recurrence") or {}).get("anchor_date") or "9999"),
                str(item.get("id") or ""),
            ))
            link.update(
                task_id=prep["id"], task_title=prep.get("title") or "",
                user_status=prep.get("user_status") or "open", series_hidden=False,
            )
        elif link.get("task_id") in cleared_ids:
            # Do not offer a dead link or creation of a duplicate prep task.
            event_task.pop("prep_link", None)
            event_task.pop("prep_suggestion", None)
    # Keep the full set for credit accounting and reminder redaction.
    visible_tasks = [task for task in tasks
                     if task["user_status"] != "dismissed" and not task.get("cleared_at")]
    active_tasks = [task for task in visible_tasks if not task.get("series_hidden")]
    from .reliability import stats,associate
    counters=stats(ctx.store)
    counters["linked"]=associate(active_tasks)
    counts = ctx.store.history_counts()
    for task in visible_tasks:
        task["history_count"] = counts.get(task["id"],0)
        if include_history:
            task["history"] = ctx.store.task_history(task["id"])
    raw_sources = ctx.store.list_sources()
    sources = [serialize_source(source) for source in raw_sources]
    from .sync import read_qq_gap_entries
    for item in sources:
        if item["platform"] == "qq":
            entries = read_qq_gap_entries(ctx.store, item["id"])
            if entries is None:
                item.update(status="error",status_label="需检查",error_code="qq_gap_data",
                            error_message="QQ 回查清单异常，已保留原进度，请检查备份")
                entries = {}
            now_ts = now.timestamp()
            details = [
                {"token": token, "ts": entry["ts"], "error_code": entry.get("error_code") or "",
                 "attempts": int(entry.get("attempts") or 0),
                 "next_retry": int(entry.get("next_retry") or 0),
                 "ack_until": int(entry.get("ack_until") or 0),
                 "acknowledged": int(entry.get("ack_until") or 0) > now_ts}
                for token, entry in sorted(entries.items(), key=lambda item: -item[1]["ts"])
            ]
            active_gaps = [detail for detail in details if not detail["acknowledged"]]
            # A gap the user has already checked is still kept in gap_details
            # for audit/undo, but it must no longer drive "待核对" counts, the
            # top warning, attention sorting, or the recheck button.
            item["gap_count"] = len(active_gaps)
            item["gap_times"] = sorted({detail["ts"] for detail in active_gaps}, reverse=True)[:5]
            item["acknowledged_gap_count"] = len(details) - len(active_gaps)
            item["gap_details"] = details
    usage = ctx.store.usage_since(_today_start_iso(now))
    profile_name = None
    profile_fields = profile_fields_for_edit(None)
    if ctx.profile_path is not None:
        try:
            loaded_profile = load_profile(ctx.profile_path)
            profile_name = loaded_profile.get("name")
            profile_fields = profile_fields_for_edit(loaded_profile)
        except ProfileError:
            profile_name = None
    runtime = ctx.runtime.snapshot()
    unresolved_media = ctx.store.recent_unresolved(days=7, now=now)
    port = runtime.get("port")
    visual_sources = [source for source in raw_sources if is_visual(source)]
    visual_enabled = [source for source in visual_sources if source["enabled"]]
    wechat = {
        "mode": "visual",
        "reading_theme": ctx.store.get_meta("wechat_reading_theme", "rhine"),
        "coverage": [coverage.row(ctx.store, source) for source in visual_enabled],
        "total": len(visual_sources),
        "enabled": len(visual_enabled),
        "errors": sum(1 for source in visual_enabled if source["state"].get("status") == "error"),
        "last_success_at": max(
            (
                str(source["state"].get("last_success_at"))
                for source in visual_enabled
                if source["state"].get("last_success_at")
            ),
            default=None,
        ),
        "syncing": bool(runtime.get("syncing")) and runtime.get("active_scope") != "qq_review",
        "stop_requested": bool(runtime.get("visual_stop_requested")),
    }
    from .journal import inbox
    changes = notice_changes.inbox(ctx.store)
    notifications = inbox(ctx.store, tasks, now)
    last_digest = ctx.store.get_meta("last_digest")
    if last_digest and not any(
        last_digest == entry["title"] + "\n" + entry["body"] for entry in notifications
    ):
        last_digest = None
    return {
        "ok": True,
        "generated_at": now.isoformat(timespec="seconds"),
        "now": now.isoformat(timespec="seconds"),
        "tasks": visible_tasks,
        "category_rules": categories.RULES,
        "event_prep_templates": event_prep.public_templates(),
        "notice_changes": changes,
        "briefing": briefing.build(ctx.store, active_tasks, changes, now),
        "capacity": build_capacity(active_tasks, now),
        "capacity_forecast": build_capacity(active_tasks, now, start_offset=1),
        "reliability":counters,
        "habit_suggestions": find_habit_suggestions(
            active_tasks, ctx.store.dismissed_habit_keys(), now=now
        ),
        "reminders": {
            "enabled": ctx.store.get_meta("reminders_enabled", "1") != "0",
            **reminders.schedule_state(ctx.store),
            "inbox": notifications,
            "last_digest": last_digest,
        },
        "sources": sources,
        "usage_today": {
            **usage,
            "day_start": _today_start_iso(now),
        },
        "unresolved_media": unresolved_media,
        "wechat": wechat,
        "runtime": runtime,
        "autostart": ctx.autostart_info,
        "desktop_preferences": desktop_preferences.load_preferences(),
        "settings": {
            "profile_name": profile_name,
            "profile_fields": profile_fields,
            "model": ctx.settings.model,
            "api_key_configured": bool(ctx.settings.api_key),
            "provider": ctx.settings.provider,
            "base_url": ctx.settings.base_url,
            "providers": provider_options(),
            "provider_profiles": profile_list,
            "active_provider_profile": active_profile,
            "web_url": f"http://127.0.0.1:{port}" if port else None,
            "wechat_mode": "visual_ocr",
            "qq_sync_mode": "once_per_logon_then_manual",
            "assistant_version": __version__,
            "flag_labels": FLAG_LABELS,
        },
    }


def _apply_live_settings(ctx: AppContext, server, new_settings: Settings) -> None:
    ctx.settings = new_settings
    worker_service = getattr(getattr(ctx, "worker", None), "service", None)
    supervisor = getattr(getattr(server, "service_actions", None), "__self__", None)
    supervised_service = getattr(supervisor, "service", None)
    seen = set()
    for service in (worker_service, supervised_service):
        if service is None or id(service) in seen:
            continue
        seen.add(id(service))
        apply = getattr(service, "apply_settings", None)
        if callable(apply):
            apply(new_settings)
        elif getattr(service, "settings", None) is not None:
            service.settings = new_settings


class NoticeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], ctx: AppContext):
        self.ctx = ctx
        super().__init__(server_address, Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = f"NoticeAssistant/{__version__}"
    protocol_version = "HTTP/1.1"

    @property
    def ctx(self) -> AppContext:
        return self.server.ctx  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.debug("%s - %s", self.address_string(), fmt % args)

    def _send_bytes(
        self, body: bytes, *, status: int = 200, content_type: str, cache: str = "no-store",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload: Any, *, status: int = 200, extra_headers: dict[str, str] | None = None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            data, status=status, content_type="application/json; charset=utf-8",
            extra_headers=extra_headers,
        )

    def _discard_rejected_body(self):
        # On Windows closing a socket with unread data can discard the 403/415
        # response. Drain a bounded body without parsing or dispatching it.
        self.close_connection = True
        if self.command!="POST" or self.headers.get("Transfer-Encoding"):
            return
        timeout=self.connection.gettimeout()
        try:
            length=int(self.headers.get("Content-Length",0))
            if 0 < length <= 65536:
                self.connection.settimeout(0.3)
                self.rfile.read(length)
        except (ValueError,OSError):
            pass
        finally:
            self.connection.settimeout(timeout)

    def _local_request(self) -> bool:
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            allowed.update({"127.0.0.1", "localhost"})
        if (host not in allowed or (origin is not None and origin != f"http://{host}")
                or self.headers.get("Sec-Fetch-Site") == "cross-site" and self.command == "POST"):
            self._discard_rejected_body()
            self._json({"ok": False, "error": "仅允许从本机事务台访问"}, status=403)
            return False
        return True

    def _read_json(self, *, limit: int = 64 * 1024) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > limit:
            self.close_connection = True
            # Let a local client read the 413 before the socket closes.  With
            # unread request data on Windows, close() otherwise resets the
            # connection and the client sees ConnectionAborted instead of the
            # structured error.  Only drain a bounded amount and never parse
            # or dispatch an over-limit body.
            if (
                length <= 16 * 1024 * 1024
                and self.command == "POST"
                and not self.headers.get("Transfer-Encoding")
            ):
                previous_timeout = None
                try:
                    previous_timeout = self.connection.gettimeout()
                    self.connection.settimeout(0.5)
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(65536, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                except OSError:
                    pass
                finally:
                    try:
                        self.connection.settimeout(previous_timeout)
                    except OSError:
                        pass
            self._json({"ok": False, "error": "请求体过大"}, status=413)
            return None
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json({"ok": False, "error": "请求体不是合法 JSON"}, status=400)
            return None
        if not isinstance(payload, dict):
            self._json({"ok": False, "error": "请求体必须是 JSON 对象"}, status=400)
            return None
        return payload

    def do_GET(self) -> None:  # noqa: N802
        if not self._local_request():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path in {"/", "/index.html"}:
            return self._serve_static("index.html", "text/html; charset=utf-8")
        if path == "/favicon.ico":
            return self._serve_static("assets/daybook.ico", "image/x-icon")
        if path == "/assets/garden.jpg":
            return self._serve_static("assets/garden.jpg", "image/jpeg")
        if path == "/assets/garden-moon.png":
            return self._serve_static("assets/garden-moon.png", "image/png")
        if path == "/assets/ops.css":
            return self._serve_static("ops.css", "text/css; charset=utf-8")
        if path == "/assets/app.css":
            return self._serve_static("app.css", "text/css; charset=utf-8")
        if path == "/assets/intro.js":
            return self._serve_static("intro.js", "text/javascript; charset=utf-8")
        if path == "/assets/app.js":
            return self._serve_static("app.js", "text/javascript; charset=utf-8")
        if path == "/assets/theme.css":
            return self._serve_static("theme.css", "text/css; charset=utf-8")
        if path == "/assets/theme.js":
            return self._serve_static("theme.js", "text/javascript; charset=utf-8")
        if path == "/assets/desktop-shell.js":
            return self._serve_static("desktop-shell.js", "text/javascript; charset=utf-8")
        if path == "/assets/planner.css":
            return self._serve_static("planner.css", "text/css; charset=utf-8")
        if path == "/assets/planner-tools.js":
            return self._serve_static("planner-tools.js", "text/javascript; charset=utf-8")
        if path == "/assets/planner-actions.js":
            return self._serve_static("planner-actions.js", "text/javascript; charset=utf-8")
        if path == "/assets/planner.js":
            return self._serve_static("planner.js", "text/javascript; charset=utf-8")
        if path == "/favicon.ico":
            return self._send_bytes(b"", status=204, content_type="image/x-icon")
        if path == "/api/health":
            return self._json(
                {
                    "ok": True,
                    "service": "notice-assistant",
                    "version": __version__,
                    "pid": os.getpid(),
                    "time": now_iso(),
                    "worker_running": bool(self.ctx.runtime.snapshot().get("worker_running")),
                    "phase": self.ctx.runtime.snapshot().get("phase"),
                }
            )
        if path == "/api/planner/context":
            from .planner.input import ValidationError as PlannerValidationError
            from .planner.service import context_for_store
            try:
                raw_days = query.get("days", ["7"])[0]
                try:
                    days = int(raw_days)
                except (TypeError, ValueError):
                    raise PlannerValidationError(
                        [{"field": "days", "code": "type", "message": "days 必须是 1–7 的整数"}]
                    )
                # Read-only snapshot: no worker trigger, model call, mention
                # change, task mutation, reminder change or sync cursor write.
                planner_now = self.ctx.planner_now
                result = context_for_store(
                    self.ctx.store,
                    days=days,
                    now=int(planner_now.timestamp() // 60) if planner_now else None,
                )
                from .planner.adoption import history
                result["adoptions"] = history(self.ctx.store, planner_now)
                result["adoption_enabled"] = True
                from .planner.execution import review
                result["execution"] = review(self.ctx.store,planner_now)
                from .planner.study import projects
                result["preparation"] = projects(
                    self.ctx.store.list_tasks(),
                    planner_now or datetime.now(SHANGHAI),
                    self.ctx.store,
                )
            except PlannerValidationError as exc:
                return self._json(
                    {"ok": False, "status": "invalid_input", "error": "参数不合法", "errors": exc.errors},
                    status=400,
                )
            except Exception:
                LOG.exception("planner context failed")
                return self._json(
                    {"ok": False, "status": "internal_error", "error": "读取时间沙盘只读快照失败"},
                    status=500,
                )
            try:
                return self._json(result)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # A newer drag/request may abort an older one; that is not an API failure.
                return
        if path == "/api/state":
            try:
                include_history = query.get("light", ["0"])[0].lower() not in {"1", "true", "yes"}
                import time
                started=time.monotonic()
                with self.ctx.store._lock:
                    revision=(self.ctx.store.conn.total_changes, self.ctx.runtime.snapshot(), int(time.time()//15))
                tag=self.headers.get("If-None-Match")
                if not include_history and tag and (revision,tag)==getattr(self.server,"light_cache",None):
                    self.send_response(304)
                    self.send_header("ETag",tag)
                    self.send_header("Cache-Control","no-store")
                    self.end_headers()
                    return
                data = build_state(self.ctx, include_history=include_history)
                if time.monotonic()-started>0.25:
                    LOG.warning("slow_dashboard elapsed_ms=%d tasks=%d",int(1000*(time.monotonic()-started)),len(data["tasks"]))
                stable = {k:v for k,v in data.items() if k not in ("now","generated_at")}
                raw = json.dumps(stable, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                etag = '"' + hashlib.sha1(raw).hexdigest() + '"'
                if not include_history:
                    self.server.light_cache=(revision,etag)
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self._json(data, extra_headers={"ETag": etag})
            except Exception as exc:  # never leak internal details to the page
                LOG.exception("failed building state")
                return self._json(
                    {"ok": False, "error": f"读取本地状态失败：{type(exc).__name__}"},
                    status=500,
                )
        history_match = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/history", path)
        if history_match:
            task_id = unquote(history_match.group(1))
            task = self.ctx.store.get_task(task_id)
            if not task or task.get("cleared_at"):
                return self._json({"ok": False, "error": "任务不存在"}, status=404)
            return self._json({
                "ok": True,
                "task_id": task_id,
                "history": self.ctx.store.task_history(task_id),
            })
        if path == "/api/sync-errors":
            from .sync_log import recent
            return self._json({"ok": True, "events": recent(self.ctx.store)})
        if path == "/api/backups":
            alert=backup_dir_for(self.ctx.store.path)/"rotation.alert"
            return self._json({
                "ok": True,
                "backups": list_backups(self.ctx.store.path),
                "alert":alert.read_text(encoding="utf8") if alert.exists() else "",
                "auto_backup_date": self.ctx.store.get_meta("auto_backup_date"),
            })
        if path == "/api/diagnostics":
            try:
                conn = self.ctx.store.conn
                integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
                now = datetime.now(SHANGHAI)
                sources = []
                for source in self.ctx.store.list_sources():
                    state = source.get("state") or {}
                    if state.get("status") == "error" or state.get("error_message"):
                        sources.append({
                            "id": source["id"],
                            "platform": source["source"],
                            "name": source["conversation_name"],
                            "status": state.get("status"),
                            "error_code": state.get("error_code"),
                            "error_message": state.get("error_message"),
                            "last_attempt_at": state.get("last_attempt_at"),
                        })
                return self._json({
                    "ok": True,
                    "generated_at": now.isoformat(timespec="seconds"),
                    "version": __version__,
                    "database": {
                        "path": str(self.ctx.store.path),
                        "size_bytes": self.ctx.store.path.stat().st_size,
                        "integrity": integrity,
                        "schema_version": self.ctx.store.get_meta("schema_version"),
                    },
                    "runtime": self.ctx.runtime.snapshot(),
                    "sources_with_errors": sources,
                    "usage_today": self.ctx.store.usage_since(_today_start_iso(now)),
                    "counts": {
                        "tasks": len(self.ctx.store.list_tasks()),
                        "backups": len(list_backups(self.ctx.store.path)),
                    },
                })
            except Exception:
                LOG.exception("diagnostics failed")
                return self._json({"ok": False, "error": "读取诊断信息失败"}, status=500)
        if path == "/api/export":
            data = build_state(self.ctx, include_history=True)
            export = {
                "ok": True,
                "exported_at": data["generated_at"],
                "version": __version__,
                "tasks": data["tasks"],
                "sources": data["sources"],
            }
            body = json.dumps(export, ensure_ascii=False, indent=2).encode("utf-8")
            name = "notice-assistant-export-" + data["generated_at"][:10] + ".json"
            return self._send_bytes(
                body, content_type="application/json; charset=utf-8",
                extra_headers={"Content-Disposition": f'attachment; filename="{name}"'},
            )
        return self._json({"ok": False, "error": "not found"}, status=404)

    def _serve_static(self, name: str, content_type: str) -> None:
        # Only a fixed allow-list of files is served; no path traversal surface.
        allowed = {
            "index.html", "app.css", "app.js", "intro.js", "theme.css", "theme.js", "ops.css",
            "planner.css", "planner.js", "planner-actions.js", "planner-tools.js",
            "desktop-shell.js", "assets/daybook.ico", "assets/garden.jpg", "assets/garden-moon.png",
        }
        if name not in allowed:
            return self._json({"ok": False, "error": "not found"}, status=404)
        path = WEB_DIR / name
        try:
            body = path.read_bytes()
        except OSError:
            return self._json({"ok": False, "error": "页面资源缺失"}, status=500)
        return self._send_bytes(body, content_type=content_type)

    def do_HEAD(self) -> None:  # noqa: N802
        return self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if not self._local_request():
            return
        if self.headers.get_content_type() != "application/json":
            self._discard_rejected_body()
            return self._json({"ok": False, "error": "请提交 JSON"}, status=415)
        payload = self._read_json(
            limit=(
                8 * 1024 * 1024 if path in ("/api/planner/timetable/pdf", "/api/planner/timetable/ai")
                else 512 * 1024 if path == "/api/profile/import"
                else 64 * 1024
            )
        )
        if payload is None:
            return
        individual = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/[^/]+", path)
        if individual and (self.ctx.store.get_task(individual.group(1)) or {}).get("cleared_at"):
            return self._json({"ok": False, "error": "任务已清理，请刷新后重试"}, status=404)
        if path == "/api/profile/import":
            if self.ctx.profile_path is None:
                return self._json({"ok": False, "error": "当前本地服务没有配置用户档案路径，无法导入"}, status=409)
            try:
                target = save_profile(self.ctx.profile_path, payload)
            except ProfileError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except OSError:
                LOG.exception("profile import failed")
                return self._json({"ok": False, "error": "用户档案写入失败，请检查 config 目录写入权限"}, status=500)
            profile = load_profile(target)
            return self._json({
                "ok": True,
                "profile_name": profile.get("name", ""),
                "groups": len(profile.get("groups") or {}),
            })
        if path == "/api/profile/fields":
            if self.ctx.profile_path is None:
                return self._json({"ok": False, "error": "当前本地服务没有配置用户档案路径，无法保存"}, status=409)
            try:
                current = load_profile(self.ctx.profile_path)
            except ProfileError:
                current = {}
            try:
                updated = update_profile_fields(current, payload)
                target = save_profile(self.ctx.profile_path, updated)
            except ProfileError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except OSError:
                LOG.exception("profile fields save failed")
                return self._json({"ok": False, "error": "用户档案写入失败，请检查 config 目录写入权限"}, status=500)
            saved = load_profile(target)
            return self._json({
                "ok": True, "profile_name": saved.get("name", ""),
                "profile_fields": profile_fields_for_edit(saved),
            })
        if path == "/api/settings/providers/save":
            try:
                saved = provider_profiles.save(self.ctx.store, self.ctx.settings, payload)
            except ProviderError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            if saved["profile"]["active"]:
                raw = next(
                    p for p in provider_profiles.load(self.ctx.store, self.ctx.settings)["profiles"]
                    if p["id"] == saved["profile"]["id"]
                )
                if self.ctx.env_path is None:
                    return self._json({"ok": False, "error": "当前本地服务没有配置 .env 路径，无法保存模型设置"}, status=409)
                try:
                    save_env_updates(self.ctx.env_path, {
                        "NOTICE_PARSER_PROVIDER": raw["preset"],
                        "DEEPSEEK_BASE_URL": raw["base_url"],
                        "DEEPSEEK_MODEL": raw["model"],
                        "NOTICE_PARSER_DEEPSEEK_API_KEY": raw["api_key"],
                    })
                except OSError:
                    LOG.exception("model settings write failed")
                    return self._json({"ok": False, "error": "模型设置写入 .env 失败，请检查文件写入权限"}, status=500)
                new_settings = replace(
                    self.ctx.settings, api_key=raw["api_key"], model=raw["model"],
                    provider=raw["preset"], base_url=raw["base_url"],
                )
                _apply_live_settings(self.ctx, self.server, new_settings)
            profiles, active = provider_profiles.directory(self.ctx.store, self.ctx.settings)
            return self._json({
                "ok": True, "created": saved["created"], "profile": saved["profile"],
                "provider_profiles": profiles, "active_provider_profile": active,
            })
        if path == "/api/settings/providers/activate":
            profile_id = str(payload.get("id") or "").strip()
            data = provider_profiles.load(self.ctx.store, self.ctx.settings)
            profile = next((p for p in data["profiles"] if p["id"] == profile_id), None)
            if profile is None:
                return self._json({"ok": False, "error": "供应商不存在，请刷新后重试"}, status=400)
            if not profile.get("api_key"):
                return self._json({"ok": False, "error": "该供应商还没有配置 API Key，请先编辑"}, status=400)
            if self.ctx.env_path is None:
                return self._json({"ok": False, "error": "当前本地服务没有配置 .env 路径，无法切换供应商"}, status=409)
            try:
                save_env_updates(self.ctx.env_path, {
                    "NOTICE_PARSER_PROVIDER": profile["preset"],
                    "DEEPSEEK_BASE_URL": profile["base_url"],
                    "DEEPSEEK_MODEL": profile["model"],
                    "NOTICE_PARSER_DEEPSEEK_API_KEY": profile["api_key"],
                })
            except OSError:
                LOG.exception("model settings write failed")
                return self._json({"ok": False, "error": "模型设置写入 .env 失败，请检查文件写入权限"}, status=500)
            new_settings = replace(
                self.ctx.settings, api_key=profile["api_key"], model=profile["model"],
                provider=profile["preset"], base_url=profile["base_url"],
            )
            _apply_live_settings(self.ctx, self.server, new_settings)
            provider_profiles.activate(self.ctx.store, self.ctx.settings, profile_id)
            profiles, active = provider_profiles.directory(self.ctx.store, self.ctx.settings)
            return self._json({
                "ok": True, "active_provider_profile": active,
                "provider": profile["preset"], "model": profile["model"],
                "provider_profiles": profiles,
            })
        if path == "/api/settings/providers/delete":
            try:
                provider_profiles.remove(self.ctx.store, self.ctx.settings, str(payload.get("id") or ""))
            except ProviderError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            profiles, active = provider_profiles.directory(self.ctx.store, self.ctx.settings)
            return self._json({"ok": True, "provider_profiles": profiles, "active_provider_profile": active})
        if path == "/api/settings/providers/balance":
            data = provider_profiles.load(self.ctx.store, self.ctx.settings)
            profile = next((p for p in data["profiles"] if p["id"] == str(payload.get("id") or "")), None)
            if profile is None:
                return self._json({"ok": False, "error": "供应商不存在，请刷新后重试"}, status=400)
            if not profile.get("api_key"):
                return self._json({"ok": False, "supported": False, "message": "未配置 API Key"})
            try:
                result = fetch_provider_balance(profile["preset"], profile["base_url"], profile["api_key"])
            except ProviderError as exc:
                return self._json({"ok": False, "supported": True, "message": str(exc)})
            if result.get("supported"):
                return self._json({"ok": True, **result})
            return self._json({"ok": True, "supported": False, "message": result.get("message", "该供应商暂不支持余额查询")})
        if path == "/api/settings/provider/models":
            provider_id = str(payload.get("provider") or self.ctx.settings.provider or "deepseek").strip()
            try:
                preset = get_provider(provider_id)
                if provider_id == "custom":
                    requested = payload.get("base_url")
                    if not isinstance(requested, str):
                        return self._json({"ok": False, "error": "请填写自定义供应商的 base_url"}, status=400)
                    base = normalize_base_url(requested)
                else:
                    base = preset["base_url"]
            except ProviderError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            api_key = payload.get("api_key")
            if api_key is not None and not isinstance(api_key, str):
                return self._json({"ok": False, "error": "API Key 必须是文本"}, status=400)
            key = (api_key or "").strip()
            profile_id = payload.get("profile_id")
            if not key:
                cfg = self.ctx.settings
                if profile_id:
                    profiles = provider_profiles.load(self.ctx.store, cfg)["profiles"]
                    row = next((p for p in profiles if p["id"] == profile_id), None)
                    if row and provider_profiles.same_endpoint(row, provider_id, base):
                        key = row.get("api_key") or ""
                elif cfg.provider == provider_id and cfg.base_url.rstrip("/") == base.rstrip("/"):
                    key = cfg.api_key or ""
            if not key:
                return self._json({"ok": False, "error": "请先填写 API Key，再获取模型列表"}, status=400)
            try:
                models = list_provider_models(base, key)
            except ProviderError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            return self._json({
                "ok": True,
                "provider": provider_id,
                "base_url": base,
                "models": models,
                "count": len(models),
            })
        if path == "/api/settings/providers/test":
            provider_id = str(payload.get("provider") or payload.get("preset") or "deepseek").strip()
            raw_key = payload.get("api_key")
            if raw_key is not None and not isinstance(raw_key, str):
                return self._json({"ok": False, "error": "API Key 必须是文本"}, status=400)
            try:
                preset = get_provider(provider_id)
                if provider_id == "custom":
                    base_raw = payload.get("base_url")
                    if not isinstance(base_raw, str):
                        return self._json({"ok": False, "error": "请填写自定义供应商的 base_url"}, status=400)
                    base = normalize_base_url(base_raw)
                else:
                    base = preset["base_url"]
                model = provider_profiles._clean_model(payload.get("model"))
                entered = provider_profiles._clean_key((raw_key or "").strip())
            except ProviderError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            profile_id = str(payload.get("profile_id") or "").strip()
            saved_key = ""
            if profile_id:
                saved = provider_profiles.load(self.ctx.store, self.ctx.settings)
                row = next((p for p in saved["profiles"] if p["id"] == profile_id), None)
                if row is None:
                    return self._json({"ok": False, "error": "供应商不存在，请刷新后重试"}, status=400)
                saved_key = str(row.get("api_key") or "")
                if not provider_profiles.same_endpoint(row, provider_id, base) and (not entered or entered == saved_key):
                    return self._json({"ok": False, "error": "接口已更改，请填写对应的 API Key"}, status=400)
            if entered:
                key = entered
                key_source = "saved" if saved_key and entered == saved_key else "new"
            elif saved_key:
                key = saved_key
                key_source = "saved"
            else:
                return self._json({"ok": False, "error": "请先填写 API Key，或在编辑供应商时使用已保存的密钥"}, status=400)
            probe = replace(
                self.ctx.settings, api_key=key, base_url=base, model=model,
                provider=provider_id, max_retries=0, timeout_s=min(20.0, self.ctx.settings.timeout_s),
            )
            started = time.monotonic()
            try:
                completion = DeepSeekClient(probe).complete(
                    "你是连接测试助手，只输出一个 JSON 对象。",
                    '连接测试，请只返回以下 JSON：{"ok":true}',
                )
            except ConfigError as exc:
                return self._json({"ok": False, "error": str(exc), "code": "config", "key_source": key_source})
            except DeepSeekError as exc:
                return self._json({
                    "ok": False, "error": str(exc),
                    "code": getattr(exc, "code", None) or "ai_error",
                    "model": model, "key_source": key_source,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                })
            return self._json({
                "ok": True, "message": "连接成功",
                "model": completion.model or model, "requested_model": model,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                "key_source": key_source,
            })
        if path == "/api/settings/model":
            api_key = payload.get("api_key")
            model = payload.get("model")
            if api_key is not None and not isinstance(api_key, str):
                return self._json({"ok": False, "error": "API Key 必须是文本"}, status=400)
            if model is not None and not isinstance(model, str):
                return self._json({"ok": False, "error": "模型名必须是文本"}, status=400)
            old = self.ctx.settings
            provider_raw = payload.get("provider")
            if provider_raw is not None and not isinstance(provider_raw, str):
                return self._json({"ok": False, "error": "供应商必须是文本"}, status=400)
            provider_id = str(provider_raw or old.provider or "deepseek").strip()
            try:
                preset = get_provider(provider_id)
                if provider_id == "custom":
                    base_raw = payload.get("base_url")
                    if base_raw is None:
                        base_raw = old.base_url if old.provider == "custom" else ""
                    if not isinstance(base_raw, str):
                        return self._json({"ok": False, "error": "base_url 必须是文本"}, status=400)
                    base = normalize_base_url(base_raw)
                else:
                    base = preset["base_url"]
            except ProviderError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            key = (api_key or "").strip()
            if (old.api_key and (not key or key == old.api_key)
                    and (provider_id != old.provider or base.rstrip("/") != old.base_url.rstrip("/"))):
                return self._json({"ok": False, "error": "接口已更改，请填写对应的 API Key"}, status=400)
            model_name = (model or "").strip()
            if key and not re.fullmatch(r"[A-Za-z0-9._-]{10,300}", key):
                return self._json({"ok": False, "error": "API Key 格式看起来不对（请只粘贴 Key 本身，不要含空格或说明）"}, status=400)
            if model is not None and not model_name:
                return self._json({"ok": False, "error": "模型名不能为空"}, status=400)
            if model_name and not re.fullmatch(r"[A-Za-z0-9._:/-]{1,80}", model_name):
                return self._json({"ok": False, "error": "模型名格式不对"}, status=400)
            if not key and not model_name:
                return self._json({"ok": False, "error": "请填写 API Key 或模型名"}, status=400)
            if self.ctx.env_path is None:
                return self._json({"ok": False, "error": "当前本地服务没有配置 .env 路径，无法保存模型设置"}, status=409)
            updates = {
                "NOTICE_PARSER_PROVIDER": provider_id,
                "DEEPSEEK_BASE_URL": base,
            }
            if key:
                updates["NOTICE_PARSER_DEEPSEEK_API_KEY"] = key
            if model_name:
                updates["DEEPSEEK_MODEL"] = model_name
            try:
                save_env_updates(self.ctx.env_path, updates)
            except OSError:
                LOG.exception("model settings write failed")
                return self._json({"ok": False, "error": "模型设置写入 .env 失败，请检查文件写入权限"}, status=500)
            new_settings = replace(
                old,
                api_key=key or old.api_key,
                model=model_name or old.model,
                provider=provider_id,
                base_url=base,
            )
            _apply_live_settings(self.ctx, self.server, new_settings)
            return self._json({
                "ok": True,
                "api_key_configured": bool(new_settings.api_key),
                "model": new_settings.model,
                "provider": new_settings.provider,
                "base_url": new_settings.base_url,
            })
        if path == "/api/autostart":
            action = str(payload.get("action") or "").strip()
            if action not in ("enable", "disable"):
                return self._json({"ok": False, "error": "无效的开机自启操作"}, status=400)
            if action == "enable":
                ok, message = autostart.enable_autostart()
            else:
                ok, message = autostart.disable_autostart()
            info = autostart.autostart_info()
            self.ctx.autostart_info = info
            if not ok:
                reason = (message or "未知错误").strip()
                return self._json({
                    "ok": False,
                    "error": "开机自启设置失败：" + reason,
                    "autostart": info,
                }, status=409)
            return self._json({
                "ok": True,
                "message": message.strip() or ("已开启开机自启" if action == "enable" else "已关闭开机自启"),
                "autostart": info,
            })
        if path == "/api/desktop/reading-theme":
            from .reading_art import PALETTES
            theme = payload.get("theme")
            if not isinstance(theme, str) or theme not in PALETTES:
                return self._json({"ok": False, "error": "未知的提示窗主题"}, status=400)
            self.ctx.store.set_meta("wechat_reading_theme", theme)
            self.server.light_cache = None
            return self._json({"ok": True, "theme": theme})
        if path == "/api/desktop/preferences":
            updates: dict[str, Any] = {}
            if "close_action" in payload:
                action = payload.get("close_action")
                if action not in desktop_preferences.CLOSE_ACTIONS:
                    return self._json({"ok": False, "error": "无效的关闭主窗口行为"}, status=400)
                updates["close_action"] = action
            for key in desktop_preferences.BOOLEAN_OPTIONS:
                if key in payload:
                    if not isinstance(payload[key], bool):
                        return self._json({"ok": False, "error": "开关值必须是布尔值"}, status=400)
                    updates[key] = payload[key]
            if not updates:
                return self._json({"ok": False, "error": "没有要保存的设置"}, status=400)
            try:
                saved = desktop_preferences.save_preferences(updates)
            except (OSError, ValueError):
                LOG.exception("desktop preferences write failed")
                return self._json({"ok": False, "error": "本机设置保存失败"}, status=500)
            self.server.light_cache = None
            return self._json({"ok": True, "preferences": saved})
        if path == "/api/shutdown":
            threading.Thread(
                target=self.server.shutdown, name="daybook-shutdown", daemon=True
            ).start()
            return self._json({"ok": True, "message": "正在关闭本地服务"})
        if path == "/api/planner/timetable/pdf":
            from .planner.timetable_pdf import TimetablePdfError, parse_timetable_upload
            try:
                result = parse_timetable_upload(payload)
            except TimetablePdfError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except Exception:
                LOG.exception("timetable pdf parse failed")
                return self._json({"ok": False, "error": "课表 PDF 解析失败，请稍后重试"}, status=500)
            return self._json(result)
        if path == "/api/planner/timetable/ai":
            from .planner.timetable_ai import TimetableAiError, parse_timetable_upload_ai
            try:
                result = parse_timetable_upload_ai(payload, self.ctx.settings)
            except TimetableAiError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except (DeepSeekError, ConfigError) as exc:
                return self._json({"ok": False, "error": "AI 课表识别失败：" + str(exc)}, status=502)
            except Exception:
                LOG.exception("timetable ai parse failed")
                return self._json({"ok": False, "error": "AI 课表识别失败，请稍后重试"}, status=500)
            return self._json(result)
        if path in ("/api/planner/apply", "/api/planner/undo", "/api/planner/preparation", "/api/planner/progress"):
            from .planner.adoption import change, Conflict
            from .planner.service import StaleRevisionError
            from .planner.input import ValidationError
            try:
                if path.endswith("/progress"):
                    from .planner import execution
                    result = execution.change(self.ctx,payload)
                elif path.endswith("/preparation"):
                    from .planner import study
                    result = study.change(self.ctx,payload)
                else:
                    result = change(self.ctx,payload,undo=path.endswith("/undo"))
            except (Conflict, StaleRevisionError) as exc:
                return self._json({"ok":False,"error":str(exc)},status=409)
            except (ValidationError, ValueError, TypeError) as exc:
                return self._json({"ok":False,"error":"请检查采用参数和确认信息"},status=400)
            except Exception:
                LOG.exception("planner action failed")
                return self._json({"ok":False,"error":"计划未保存，请刷新核对"},status=500)
            return self._json(result)
        if path == "/api/planner/preview":
            from .planner.input import ValidationError as PlannerValidationError
            from .planner.service import StaleRevisionError, preview_for_store
            try:
                # Only a read-only preview: the browser uploads assumptions,
                # the server reads a fresh snapshot and returns a schedule.
                result = preview_for_store(self.ctx.store, payload, now=self.ctx.planner_now)
                if result.get("mode") == "real":
                    from .planner.adoption import offer
                    result["adoption"] = offer(self.ctx.store, payload, result, self.ctx.planner_now)
                    result["limits"]["apply_enabled"] = bool(result["adoption"]["choices"])
                    result["limits"]["undo_enabled"] = True
                    from .planner.study import offers
                    from .planner.adoption import Conflict
                    try:
                        result["preparation"] = offers(self.ctx.store,payload,result,self.ctx.planner_now)
                    except Conflict as exc:
                        return self._json({"ok":False,"error":str(exc)},status=400)
            except PlannerValidationError as exc:
                return self._json(
                    {"ok": False, "status": "invalid_input", "error": "输入不合法", "errors": exc.errors},
                    status=400,
                )
            except StaleRevisionError as exc:
                return self._json(
                    {
                        "ok": False,
                        "status": "stale_context",
                        "error": str(exc),
                        "current_revision": exc.current_revision,
                    },
                    status=409,
                )
            except Exception as exc:
                LOG.exception("planner preview failed")
                return self._json(
                    {
                        "ok": False,
                        "status": "internal_error",
                        "error": f"时间沙盘预览失败：{type(exc).__name__}",
                    },
                    status=500,
                )
            try:
                return self._json(result)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # Superseded preview requests are expected to be aborted by the page.
                return
        if path=="/api/journal/search":
            from .journal import report
            try:
                return self._json(report(self.ctx.store,{"q":[str(payload.get("q",""))],"page":[payload.get("page",0)]}))
            except (TypeError,ValueError):
                return self._json({"ok":False,"error":"分页参数不正确"},status=400)
        if path=="/api/rotation/resume":
            from .backup import _LOCK
            with _LOCK:
                marker=backup_dir_for(self.ctx.store.path)/"rotation.alert"
                if not marker.exists() or marker.read_text(encoding="utf8")!=payload.get("alert"):
                    return self._json({"ok":False,"error":"请刷新后核对备份"},status=409)
                marker.unlink()
            return self._json({"ok":True})
        if path in ("/api/feedback","/api/inbox","/api/pin"):
            from . import journal
            store=self.ctx.store
            try:
                if path=="/api/pin":
                    from .backup import protect
                    protect(store.path,payload.get("name"),payload.get("pin"))
                elif path=="/api/inbox":
                    with store._write_scope():
                        rows=journal.read(store,"local_box",[])
                        for entry in rows:
                            if entry["id"]==payload.get("id"):
                                entry["seen"]=True
                        journal.write(store,"local_box",rows)
                elif payload.get("remove"):
                    with store._write_scope():
                        cases=journal.read(store,"local_cases",{})
                        cases.pop(str(payload["remove"]),None)
                        journal.write(store,"local_cases",cases)
                else:
                    journal.feedback(store,payload)
                return self._json({"ok":True})
            except (ValueError,OSError):
                return self._json({"ok":False,"error":"记录不存在、内容不完整或无法写入"},status=400)
        if path == "/api/visual/stop":
            worker = self.ctx.worker
            if worker is None:
                return self._json(_worker_unavailable_payload(self.ctx.runtime), status=503)
            if not self.ctx.runtime.snapshot().get("syncing"):
                return self._json({"ok": True, "stopping": False})
            worker.stop_visual()
            return self._json({"ok": True, "stopping": True})
        if path.startswith(("/api/wechat/group/", "/api/qq/group/")):
            if self.ctx.runtime.snapshot().get("syncing"):
                return self._json({"ok": False, "error": "同步过程中不能更改群名单，请稍候"}, status=409)
            # Whitelist edits only save configuration. They never wake a
            # desktop capture; a later logon or an explicit 立即同步 does that.
            try:
                action = path.rsplit("/", 1)[-1]
                qq = path.startswith("/api/qq/")
                if qq and action in ("add", "rename"):
                    label = str(payload.get("name") or "").strip()
                    if not label or len(label) > 80 or not label.isprintable():
                        raise ValueError("请输入有效的 QQ 群名称")
                    if action == "add":
                        account = str(payload.get("account") or "").strip()
                        room = str(payload.get("room") or "").strip()
                        if not account:
                            with self.ctx.store._lock:
                                accounts = self.ctx.store.conn.execute(
                                    "SELECT DISTINCT account_id FROM sources WHERE source='qq' AND conversation_type='group'"
                                ).fetchall()
                            if len(accounts) == 1:
                                account = accounts[0][0]
                        for value, field in ((account, "本人 QQ 号"), (room, "QQ 群号")):
                            if not (value.isascii() and value.isdigit() and 5 <= len(value) <= 15 and not value.startswith("0")):
                                raise ValueError(f"请填写正确的{field}")
                        sid = self.ctx.store.add_source(source="qq", account_id=account,
                            conversation_id=room, conversation_name=label, conversation_type="group", enabled=True)
                        return self._json({"ok": True, "source_id": sid})
                if action == "add":
                    account, room, label = group_row(str(payload.get("name") or "").strip())
                    source_id = self.ctx.store.add_source(
                        source="wechat",
                        account_id=account,
                        conversation_id=room,
                        conversation_name=label,
                        conversation_type="group",
                        enabled=True,
                    )
                    return self._json({"ok": True, "source_id": source_id})
                source_id = payload.get("id")
                source = self.ctx.store.get_source(source_id) if type(source_id) is int else None
                if not source or source["conversation_type"] != "group" or (
                    source["source"] != "qq" if qq else not is_visual(source)
                ):
                    raise ValueError("请选择已添加的对应平台群聊")
                if action == "delete":
                    self.ctx.store.archive_group(source_id)
                    return self._json({"ok": True})
                if qq and action == "rename":
                    with self.ctx.store._write_scope():
                        self.ctx.store.conn.execute("UPDATE sources SET conversation_name=? WHERE id=?", (label, source_id))
                    return self._json({"ok": True, "name": label})
                if qq and action != "toggle":
                    raise ValueError("不支持此操作")
                if action == "reset":
                    with self.ctx.store._write_scope():
                        if self.ctx.runtime.snapshot().get("syncing"):
                            raise ValueError("同步过程中无法重置")
                        self.ctx.store.quarantine_keys([
                            f"{k}:{source_id}" for k in
                            ("capture", "analysis", "visual_anchor", "visual_anchor_context",
                             "visual_read_checkpoint")
                        ])
                        info = coverage.load(self.ctx.store,source_id)
                        info.update(status="unread",failures=0,lag=True)
                        info.pop("receipt", None)
                        self.ctx.store.conn.execute("INSERT OR REPLACE INTO app_meta VALUES (?,?)",
                            (f"visual_coverage:{source_id}",json.dumps(info)))
                    return self._json({"ok":True})
                if action == "toggle":
                    enabled = payload.get("enabled")
                    if not isinstance(enabled, bool):
                        raise ValueError("enabled 必须是布尔值")
                    self.ctx.store.set_source_enabled(source_id, enabled)
                    return self._json({"ok": True, "enabled": enabled})
                if action == "rename":
                    account, room, label = group_row(str(payload.get("name") or "").strip())
                    if not self.ctx.store.rename_visual_source(source_id, account, room, label):
                        raise ValueError("改名校验失败：该群名与另一个监听群冲突")
                    return self._json({"ok": True, "name": label})
                return self._json({"ok": False, "error": "not found"}, status=404)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except Exception:
                LOG.exception("saving WeChat whitelist failed")
                return self._json({"ok": False, "error": "无法保存微信设置"}, status=500)
        if path == "/api/briefing/read":
            tokens = payload.get("tokens")
            if (not isinstance(tokens, list) or not tokens or len(tokens) > 500 or
                    any(not isinstance(t, str) or not re.fullmatch(r"[0-9a-f]{24}", t) for t in tokens)):
                return self._json({"ok": False, "error": "请选择要标记的简报条目"}, status=400)
            now = datetime.now(SHANGHAI)
            with self.ctx.store._lock:
                tasks = [serialize_task(t, now) for t in self.ctx.store.list_tasks()]
                count = briefing.acknowledge(self.ctx.store, tokens, tasks,
                                             notice_changes.inbox(self.ctx.store), now)
            return self._json({"ok": True, "read": count})
        if path == "/api/notice-changes/resolve":
            event_id = payload.get("id")
            if type(event_id) is not int or not 0 < event_id < 2**63:
                return self._json({"ok": False, "error": "无效变更编号"}, status=400)
            try:
                notice_changes.resolve(
                    self.ctx.store,
                    event_id,
                    payload.get("decision"),
                    now_iso(),
                    payload.get("target_id"),
                    prep_disposition=payload.get("prep_disposition"),
                )
            except notice_changes.PrepDecisionRequired as exc:
                return self._json(_prep_decision_payload(exc.prep), status=409)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=409)
            return self._json({"ok": True})
        if path == "/api/visual/ack":
            if self.ctx.runtime.snapshot().get("syncing"):
                return self._json({"ok": False, "error": "同步中，请稍候"}, status=409)
            sid, clue = payload.get("source_id"), payload.get("clue_id")
            if type(sid) is not int or not isinstance(clue, str) or not self.ctx.store.acknowledge_visual_clue(sid, clue):
                return self._json({"ok": False, "error": "线索已处理或不存在"}, status=404)
            return self._json({"ok": True})
        if path == "/api/qq-gap/ack":
            if self.ctx.runtime.snapshot().get("syncing"):
                return self._json({"ok": False, "error": "同步中，请稍候"}, status=409)
            sid, token = payload.get("source_id"), payload.get("token")
            if (type(sid) is not int or not isinstance(token, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", token)):
                return self._json({"ok": False, "error": "QQ 缺口参数无效"}, status=400)
            from .sync import acknowledge_qq_gap
            if not acknowledge_qq_gap(self.ctx.store, sid, token):
                return self._json({"ok": False, "error": "缺口不存在"}, status=404)
            return self._json({"ok": True})
        if path == "/api/sync":
            worker = self.ctx.worker
            if worker is None:
                return self._json(_worker_unavailable_payload(self.ctx.runtime), status=503)
            scope = payload.get("scope", "all")
            if scope == "current":
                sid = payload.get("source_id")
                if type(sid) is not int or not 0 < sid < 2**63:
                    return self._json({"ok": False, "error": "请选择一个微信群"}, status=400)
                from . import safety
                source = self.ctx.store.get_source(sid)
                if not source or not source["enabled"] or not is_visual(source):
                    return self._json({"ok": False, "error": "请选择已启用的微信群"}, status=409)
                if safety.has_capture(self.ctx.store, source):
                    return self._json({"ok": False, "error": "此群有尚未分析的缓存，请先完成分析"}, status=409)
                scope = f"current:{sid}"
            elif scope not in ("all", "wechat", "failed", "suspect", "qq_review", "reanalyze"):
                return self._json({"ok": False, "error": "无效同步范围"}, status=400)
            if scope == "qq_review":
                from .sync import qq_needs_review
                if not any(qq_needs_review(self.ctx.store, s) for s in self.ctx.store.list_sources(enabled_only=True)):
                    return self._json({"ok":False,"error":"没有需要补读的 QQ 群"}, status=409)
            elif scope == "reanalyze":
                from . import safety
                if not any(is_visual(s) and safety.has_capture(self.ctx.store, s)
                           for s in self.ctx.store.list_sources(enabled_only=True)):
                    return self._json({"ok": False, "error": "没有可用于重新分析的已缓存微信读取结果；请先正常同步一次"}, status=409)
            elif scope != "all" and not any(is_visual(s) and coverage.selected(self.ctx.store, s, scope)
                                           for s in self.ctx.store.list_sources(enabled_only=True)):
                return self._json({"ok": False, "error": "当前没有符合条件的微信群"}, status=409)
            started = worker.trigger() if scope == "all" else worker.trigger(scope)
            if started is False:
                return self._json({"ok": False, "error": "同步正在进行，请等待结束"}, status=409)
            return self._json({"ok": True, "scope": scope, "message": "已请求立即同步"}, status=202)
        prep_match = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/prepare", path)
        if prep_match:
            try:
                result = event_prep.create_prep(
                    self.ctx.store,
                    unquote(prep_match.group(1)),
                    payload.get("template"),
                    now=self.ctx.planner_now or datetime.now(SHANGHAI),
                )
            except event_prep.PrepError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=exc.status)
            except Exception:
                LOG.exception("event preparation task creation failed")
                return self._json(
                    {"ok": False, "error": "准备任务生成失败，请稍后重试"}, status=500
                )
            return self._json(result)

        pref = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/preference", path)
        if pref:
            try:
                categories.set_preference(self.ctx.store, pref[1], payload)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            return self._json({"ok": True})
        if path == "/api/tasks/manual":
            category = payload.get("category", "")
            if not categories.valid(category):
                return self._json({"ok": False, "error": "无效的任务分类"}, status=400)
            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                return self._json({"ok": False, "error": "请填写要记录的事情"}, status=400)
            text = text.strip()
            if len(text) > MAX_MANUAL_TEXT:
                return self._json(
                    {"ok": False, "error": f"手动录入最多 {MAX_MANUAL_TEXT} 字"}, status=400
                )
            try:
                now = datetime.now(SHANGHAI)
                result = parse_manual_text(
                    text,
                    now=now,
                    extractor=DeepSeekClient(self.ctx.settings),
                )
                saved = self.ctx.store.save_manual_tasks(
                    result.tasks, at=now.isoformat(timespec="seconds"), category=category
                )
                if any(result.usage.values()):
                    self.ctx.store.record_usage(
                        source_id=None,
                        usage=result.usage,
                        batch_count=1,
                        batches_succeeded=1,
                        at=now.isoformat(timespec="seconds"),
                    )
                return self._json({
                    "ok": True,
                    "created": saved["created"],
                    "updated": saved["updated"],
                    "warnings": result.warnings,
                    "fallback": result.fallback,
                }, status=201)
            except Exception:
                LOG.exception("manual entry failed")
                return self._json(
                    {"ok": False, "error": "手动录入失败，请稍后重试"}, status=500
                )

        if path == "/api/habits/accept":
            task_id = str(payload.get("task_id") or "")
            try:
                now = datetime.now(SHANGHAI)
                suggestions = find_habit_suggestions(
                    self.ctx.store.list_tasks(),
                    self.ctx.store.dismissed_habit_keys(),
                    now=now,
                )
                suggestion = next((s for s in suggestions if s["task_id"] == task_id), None)
                if suggestion is None:
                    raise ValueError("这条习惯建议已经失效")
                task = self.ctx.store.get_task(task_id)
                if task is None:
                    return self._json({"ok": False, "error": "任务不存在"}, status=404)
                raw = f"每{suggestion['weekday_label']}" + (
                    f" {suggestion['time']}" if suggestion.get("time") else ""
                )
                rule = normalize_recurrence({
                    "freq": "weekly",
                    "weekday": suggestion["weekday"],
                    "time": suggestion.get("time"),
                    "precision": "datetime" if suggestion.get("time") else "date",
                    "raw": raw,
                })
                if rule is None:
                    raise ValueError("无法生成重复规则")
                updated = self.ctx.store.edit_task(
                    task_id,
                    title=task["title"],
                    action=task["action"],
                    steps=task.get("steps") or [],
                    deadline=task.get("deadline"),
                    event_start=task.get("event_start"),
                    recurrence=with_series(rule, task_id),
                    uncertainties=task.get("uncertainties"),
                    at=now.isoformat(timespec="seconds"),
                )
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except Exception:
                LOG.exception("accept habit suggestion failed")
                return self._json({"ok": False, "error": "保存重复规则失败"}, status=500)
            return self._json({"ok": True, "task": serialize_task(updated, now)})
        if path == "/api/habits/dismiss":
            key = str(payload.get("key") or "")
            if not re.fullmatch(r"habit_[0-9a-f]{12}", key):
                return self._json({"ok": False, "error": "习惯建议编号不正确"}, status=400)
            self.ctx.store.dismiss_habit(key)
            return self._json({"ok": True})
        if path == "/api/backups/create":
            try:
                target = create_backup(self.ctx.store.path)
            except Exception:
                LOG.exception("create backup failed")
                return self._json({"ok": False, "error": "备份失败，请稍后再试"}, status=500)
            return self._json({"ok": True, "backup": target.name})
        if path == "/api/reminders/schedule":
            try:
                reminders.ReminderSchedule.parse(payload.get("schedule"))
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            self.ctx.store.set_meta("reminder_schedule", json.dumps(payload["schedule"]))
            self.server.light_cache = None
            return self._json({"ok": True, **reminders.schedule_state(self.ctx.store)})
        if path == "/api/reminders/toggle":
            enabled = payload.get("enabled")
            if not isinstance(enabled, bool):
                return self._json({"ok": False, "error": "enabled 必须是布尔值"}, status=400)
            self.ctx.store.set_meta("reminder_tick",now_iso())
            self.ctx.store.set_meta("reminders_enabled", "1" if enabled else "0")
            self.server.light_cache = None
            return self._json({"ok": True, "enabled": enabled})
        if path == "/api/backups/restore":
            name = str(payload.get("name") or "")
            if not BACKUP_NAME_RE.fullmatch(name):
                return self._json({"ok": False, "error": "备份文件名不正确"}, status=400)
            source = backup_dir_for(self.ctx.store.path) / name
            if not source.is_file():
                return self._json({"ok": False, "error": "备份不存在"}, status=404)
            if self.ctx.runtime.snapshot().get("syncing"):
                return self._json({"ok": False, "error": "正在同步，稍后再恢复备份"}, status=409)
            try:
                from .backup import restore_safely
                safety = restore_safely(self.ctx.store, source)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except Exception:
                LOG.exception("restore backup failed")
                return self._json({"ok": False, "error": "恢复备份失败"}, status=500)
            return self._json({"ok": True, "restored": name, "safety_backup": safety.name})
        shift_match = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/(prepone|plan)", path)
        if shift_match:
            task_id = unquote(shift_match.group(1))
            try:
                days = payload.get("days", 2)
                if type(days) is not int or not 1 <= days <= 7:
                    raise ValueError("提前天数必须在 1 到 7 天之间")
                now = self.ctx.planner_now or datetime.now(SHANGHAI)
                task = self.ctx.store.get_task(task_id)
                if task is None:
                    return self._json({"ok": False, "error": "任务不存在"}, status=404)
                if task.get("user_status") != "open":
                    raise ValueError("只能提前未完成的事项")
                # Preparation tasks linked to an event keep no official
                # deadline, but they have an internal arrangement bound: the
                # linked event start (and, for a materialised daily instance,
                # the end of its own anchor day).  `/plan` enforces the same
                # bound as the planner preview/adoption/replan.
                is_prep_task = event_prep.is_prep_task(self.ctx.store, task_id)
                if is_prep_task:
                    try:
                        from .planner import snapshot as planner_snapshot

                        planner_snapshot.attach_prep_bounds(
                            self.ctx.store, [task], now=int(now.timestamp() // 60)
                        )
                    except Exception:
                        LOG.exception("attaching preparation bound failed")
                current_limit = plan_details(task)["limit"]
                due = _parse_iso(current_limit)
                prep_release = (
                    _parse_iso(task.get("prep_release") or "") if is_prep_task else None
                )
                prep_date_only = bool(task.get("prep_limit_date_only"))
                if "clear" in payload and type(payload["clear"]) is not bool:
                    raise ValueError("无效的清除选项")
                if payload.get("replace_work") != task["plan"].get("work",{}).get("token"):
                    raise ValueError("任务进度已改变，请刷新后核对")
                if payload.get("replace_study") != task["plan"].get("study",{}).get("token"):
                    raise ValueError("准备进度已变化，请重新打开计划并确认")
                if payload.get("replace_adoption") != task["plan"].get("adoption"):
                    raise ValueError("时间沙盘已安排多个工作段，请重新打开并确认替换")
                if (
                    "expected_limit" in payload
                    and payload.get("expected_limit") != current_limit
                    # Older callers send null for a deadline-free prep task.
                    and not (
                        is_prep_task
                        and payload.get("expected_limit") is None
                        and task.get("deadline") is None
                    )
                ):
                    raise ValueError("正式时间已变动，请重新打开计划")
                plan = {}
                if not payload.get("clear"):
                    if shift_match[2] == "prepone" and is_prep_task:
                        raise ValueError("准备任务无截止时间，请用「安排个人计划」")
                    if not due and not is_prep_task:
                        raise ValueError("请先设置正式时间")
                    minutes = payload.get("minutes", task.get("plan", {}).get("minutes", 0))
                    if type(minutes) is not int or not 0 <= minutes <= 43200:
                        raise ValueError("预计耗时请填 0 至 43200 分钟")
                    start = due - timedelta(days=days) if shift_match[2] == "prepone" else _parse_iso(payload.get("at") or "")
                    if not start or start <= now:
                        raise ValueError("计划时间应在现在之后")
                    if is_prep_task and prep_release is not None and start < prep_release:
                        raise ValueError(
                            "这是所属日期 "
                            + prep_release.strftime("%m月%d日")
                            + " 的每日准备，不能提前到当天之前安排"
                        )
                    if due is not None and start >= due:
                        if is_prep_task:
                            if prep_date_only:
                                raise ValueError(
                                    "原日程只写了日期、没有开始时刻；暂按当天零点前安排，请先核对开始时间"
                                )
                            raise ValueError(
                                "计划时间应在原日程开始（"
                                + due.strftime("%m月%d日 %H:%M")
                                + "）之前，不能排在日程开始之后"
                            )
                        raise ValueError("计划时间应在现在之后、正式时间之前")
                    if due is not None and minutes and start + timedelta(minutes=minutes) > due:
                        if is_prep_task:
                            need = int(
                                (start + timedelta(minutes=minutes) - due).total_seconds() // 60
                            )
                            if prep_date_only:
                                raise ValueError(
                                    f"准备时间不足，还差 {need} 分钟：原日程只写了日期，"
                                    f"暂按当天零点前完成 {minutes} 分钟，请先核对开始时间"
                                )
                            raise ValueError(
                                f"准备时间不足，还差 {need} 分钟：需在原日程开始"
                                f"（{due.strftime('%m月%d日 %H:%M')}）前完成 {minutes} 分钟"
                            )
                        raise ValueError("准备时间不足，请提前开始或调整预计耗时")
                    plan = {"at": start.isoformat(timespec="seconds"), "minutes": minutes}
                updated = self.ctx.store.save_plan(task_id, plan, expected=task)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except Exception:
                LOG.exception("prepone task failed")
                return self._json({"ok": False, "error": "提前事项失败，请稍后重试"}, status=500)
            try:
                from .planner import snapshot as planner_snapshot

                planner_snapshot.attach_prep_bounds(
                    self.ctx.store, [updated], now=int(now.timestamp() // 60)
                )
            except Exception:
                pass
            return self._json({"ok": True, "task": serialize_task(updated, now)})

        edit_match = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/edit", path)
        if edit_match:
            task_id = unquote(edit_match.group(1))
            try:
                task = self.ctx.store.get_task(task_id)
                if task is None:
                    return self._json({"ok": False, "error": "任务不存在"}, status=404)
                original = payload.get("base")
                if original is not None:
                    if not isinstance(original,dict) or original.get("user_status")!=task["user_status"]:
                        raise ValueError("任务状态已改变，请重新打开编辑")
                    for k in ("title","action","steps"):
                        if payload.get(k)==original.get(k):
                            payload[k]=task[k]
                        elif original.get(k)!=task[k] and payload.get(k)!=task[k]:
                            raise ValueError("该字段已在另一处修改，请保留草稿并重新核对")
                    if payload.get("time_text") and any(original.get(k)!=task[k] for k in ("deadline","event_start","recurrence")):
                        raise ValueError("时间或重复规则刚被修改，请重新核对")
                raw_title = payload.get("title", task["title"])
                raw_action = payload.get("action", task["action"])
                if not isinstance(raw_title, str) or not isinstance(raw_action, str):
                    raise ValueError("标题和动作必须是文本")
                title = raw_title.strip()
                action = raw_action.strip()
                if not title:
                    raise ValueError("标题不能为空")
                if len(title) > 120:
                    raise ValueError("标题最多 120 字")
                if len(action) > 2000:
                    raise ValueError("动作最多 2000 字")
                raw_steps = payload.get("steps", task.get("steps") or [])
                if isinstance(raw_steps, str):
                    raw_steps = raw_steps.splitlines()
                if not isinstance(raw_steps, list) or not all(isinstance(s, str) for s in raw_steps):
                    raise ValueError("步骤必须是文本列表")
                steps = [s.strip() for s in raw_steps if s.strip()]
                if len(steps) > 50 or any(len(s) > 500 for s in steps):
                    raise ValueError("步骤过多或单条过长")
                time_text = payload.get("time_text") or ""
                if not isinstance(time_text, str):
                    raise ValueError("时间修改必须是文本")
                time_text = time_text.strip()
                if len(time_text) > MAX_EDIT_TEXT:
                    raise ValueError(f"时间修改最多 {MAX_EDIT_TEXT} 字")
                now = datetime.now(SHANGHAI)
                deadline = task.get("deadline")
                event_start = task.get("event_start")
                recurrence = task.get("recurrence")
                usage: dict[str, int] = {}
                rec_patched = False
                if time_text:
                    interpretation = parse_time_instruction(
                        task, time_text, now=now, extractor=DeepSeekClient(self.ctx.settings)
                    )
                    patch = interpretation.patch
                    usage = interpretation.usage
                    if "deadline" in patch:
                        deadline = patch["deadline"]
                    if "event_start" in patch:
                        event_start = patch["event_start"]
                    if "recurrence" in patch:
                        recurrence = patch["recurrence"]
                        rec_patched = True
                if rec_patched:
                    if recurrence is None:
                        recurrence = None
                    else:
                        norm = normalize_recurrence(recurrence)
                        if norm is None:
                            raise ValueError("重复规律不够明确，请写成“每周三20:00”或“每月15号”")
                        norm["series_id"] = (
                            (task.get("recurrence") or {}).get("series_id") or task_id
                        )
                        recurrence = norm
                if recurrence and not (
                    (deadline or {}).get("at") or (event_start or {}).get("at")
                ):
                    if not event_prep.is_prep_task(self.ctx.store, task_id):
                        raise ValueError("设置重复还需要明确的下一次时间，请补上日期或时间")
                    # Preparation is deadline-free; keep its recurrence anchored
                    # on a date instead of inventing an official deadline.
                    if rec_patched or not recurrence.get("anchor_date"):
                        recurrence = {
                            **recurrence,
                            "anchor_date": first_occurrence_date(recurrence, now.date()).isoformat(),
                        }
                uncertainties = list(task.get("uncertainties") or [])
                if (deadline != task.get("deadline")) or (event_start != task.get("event_start")):
                    uncertainties = [
                        u for u in uncertainties
                        if not any(
                            phrase in u
                            for phrase in ("未识别到明确时间", "可在页面点「编辑」补充", "可在页面点「改时间」补充", "AI 识别暂不可用")
                        )
                    ]
                edit_meta: dict[str, Any] = {}
                updated = self.ctx.store.edit_task(
                    task_id,
                    title=title,
                    action=action,
                    steps=steps,
                    deadline=deadline,
                    event_start=event_start,
                    recurrence=recurrence,
                    uncertainties=uncertainties,
                    expected=task,
                    at=now.isoformat(timespec="seconds"),
                    meta=edit_meta,
                )
                if updated is not None and isinstance(recurrence, dict) and recurrence.get("freq") == "daily":
                    daily_instances.ensure_daily_occurrences(self.ctx.store, now=now)
                if usage and any(usage.values()):
                    self.ctx.store.record_usage(
                        source_id=None,
                        usage=usage,
                        batch_count=1,
                        batches_succeeded=1,
                        at=now.isoformat(timespec="seconds"),
                    )
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except Exception:
                LOG.exception("task edit failed")
                return self._json({"ok": False, "error": "编辑失败，请稍后重试"}, status=500)
            if updated is None:
                return self._json({"ok": False, "error": "任务不存在"}, status=404)
            return self._json({
                "ok": True,
                "task": serialize_task(updated, now),
                "changed": bool(edit_meta.get("changed")),
                "edit_id": edit_meta.get("edit_id"),
            })

        undo_edit_match = re.fullmatch(r"/api/tasks/([A-Za-z0-9_-]+)/undo-edit", path)
        if undo_edit_match:
            task_id = unquote(undo_edit_match.group(1))
            task = self.ctx.store.get_task(task_id)
            if task is None:
                return self._json({"ok": False, "error": "任务不存在"}, status=404)
            raw_edit_id = payload.get("edit_id")
            if isinstance(raw_edit_id, bool) or not isinstance(raw_edit_id, (int, str)):
                return self._json({"ok": False, "error": "缺少本次编辑记录，无法撤销"}, status=400)
            try:
                edit_id = int(raw_edit_id)
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "编辑记录编号不正确"}, status=400)
            now = datetime.now(SHANGHAI)
            try:
                updated = self.ctx.store.undo_edit(
                    task_id, edit_id, at=now.isoformat(timespec="seconds")
                )
            except EditUndoConflict as exc:
                return self._json({"ok": False, "error": str(exc)}, status=409)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            except Exception:
                LOG.exception("undo edit failed")
                return self._json({"ok": False, "error": "撤销编辑失败，请稍后重试"}, status=500)
            if updated is None:
                return self._json({"ok": False, "error": "任务不存在"}, status=404)
            return self._json({"ok": True, "task": serialize_task(updated, now)})

        if path == "/api/tasks/bulk":
            try:
                action = payload.get("action")
                affected_preps: list[dict[str, Any]] = []
                if action == "dismissed":
                    ids = payload.get("ids")
                    if isinstance(ids, list) and all(isinstance(tid, str) for tid in ids):
                        for tid in ids:
                            prep = event_prep.open_prep_summary(self.ctx.store, tid)
                            if prep is not None:
                                affected_preps.append(prep)
                    disposition = payload.get("prep_disposition")
                    if affected_preps and disposition not in {"keep", "dismiss"}:
                        body = _prep_decision_payload(affected_preps[0])
                        body["preps"] = affected_preps
                        return self._json(body, status=409)
                requested = None
                if action == "snooze":
                    now = datetime.now(SHANGHAI).replace(microsecond=0)
                    requested = _requested_snooze_until(payload, now)
                token = self.ctx.store.bulk(
                    payload.get("ids"), action, payload.get("undo"), snooze_until=requested
                )
                if affected_preps and payload.get("prep_disposition") == "dismiss":
                    for prep in affected_preps:
                        for prep_id in prep["task_ids"]:
                            self.ctx.store.set_user_status(prep_id, "dismissed")
                response = {"ok": True, "undo": token}
                if affected_preps and payload.get("prep_disposition") == "dismiss":
                    response["prep_task_ids"] = [
                        prep_id for prep in affected_preps for prep_id in prep["task_ids"]
                    ]
                if action == "snooze":
                    # Report the actual (clamped) resume time per task so the
                    # batch toast can show it instead of assuming 24 hours.
                    response["snoozed"] = []
                    for tid in payload.get("ids") or []:
                        item = self.ctx.store.get_task(tid) or {}
                        response["snoozed"].append(
                            {"id": tid, "title": item.get("title"),
                             "snoozed_until": item.get("snoozed_until")}
                        )
                return self._json(response)
            except ValueError as exc:
                return self._json({"ok":False,"error":str(exc)},status=400)

        match = re.fullmatch(
            r"/api/tasks/([A-Za-z0-9_-]+)/(status|snooze|confirm|deadline|series)", path
        )
        if not match:
            return self._json({"ok": False, "error": "not found"}, status=404)
        task_id = unquote(match.group(1))
        action = match.group(2)
        next_task = None
        extra: dict[str, Any] = {}
        try:
            if action == "status":
                status = str(payload.get("status") or "")
                if status not in {"open", "done", "dismissed"}:
                    raise ValueError("status 只能是 open、done 或 dismissed")
                frozen_at = (
                    self.ctx.planner_now.isoformat(timespec="seconds")
                    if self.ctx.planner_now else None
                )
                if status == "done":
                    completed = self.ctx.store.complete_task(task_id, at=frozen_at)
                    updated = completed["task"] if completed else None
                    next_task = completed["next_task"] if completed else None
                elif status == "dismissed":
                    prep = event_prep.open_prep_summary(self.ctx.store, task_id)
                    disposition = payload.get("prep_disposition")
                    if prep is not None and disposition not in {"keep", "dismiss"}:
                        return self._json(_prep_decision_payload(prep), status=409)
                    with self.ctx.store._write_scope():
                        skipped = self.ctx.store.skip_occurrence(task_id, at=frozen_at)
                        updated = skipped["task"] if skipped else None
                        next_task = skipped["next_task"] if skipped else None
                    if prep is not None and disposition == "dismiss":
                        for prep_id in prep["task_ids"]:
                            self.ctx.store.set_user_status(prep_id, "dismissed")
                        extra = {
                            "prep_disposition": "dismiss",
                            "prep_task_ids": list(prep["task_ids"]),
                        }
                    elif prep is not None:
                        extra = {"prep_disposition": "keep", "prep_task_ids": []}
                else:
                    updated = self.ctx.store.set_user_status(task_id, status)
            elif action == "series":
                operation = str(payload.get("action") or "")
                if operation == "pause":
                    updated = self.ctx.store.set_series_paused(task_id, True)
                elif operation == "resume":
                    updated = self.ctx.store.set_series_paused(task_id, False)
                elif operation == "end":
                    updated = self.ctx.store.set_series_ended(task_id, True)
                elif operation == "restore":
                    updated = self.ctx.store.set_series_ended(task_id, False)
                elif operation == "set_end":
                    until = payload["until"] if "until" in payload else payload.get("until_date")
                    updated = self.ctx.store.set_series_end_date(task_id, until)
                elif operation == "skip":
                    skipped = self.ctx.store.skip_occurrence(task_id)
                    updated = skipped["task"] if skipped else None
                    next_task = skipped["next_task"] if skipped else None
                else:
                    raise ValueError("未知的系列操作")
            elif action == "snooze":
                if payload.get("clear"):
                    updated = self.ctx.store.snooze_task(task_id, None)
                else:
                    now = datetime.now(SHANGHAI).replace(microsecond=0)
                    until = _requested_snooze_until(payload, now)
                    task = self.ctx.store.get_task(task_id)
                    if task:
                        until = clamp_snooze_until(task, until, now)
                    if until <= now:
                        raise ValueError("稍后恢复时间必须晚于现在，且早于下一段计划或正式时间")
                    updated = self.ctx.store.snooze_task(task_id, until.isoformat(timespec="seconds"))
            elif action == "confirm":
                updated = self.ctx.store.set_review_confirmed(
                    task_id, bool(payload.get("confirmed", True))
                )
            else:
                at = _parse_iso(str(payload.get("at") or ""))
                if at is None:
                    raise ValueError("at 必须是带时区的 ISO 时间")
                updated = self.ctx.store.override_deadline(
                    task_id, at.isoformat(timespec="seconds")
                )
        except ValueError as exc:
            return self._json({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            LOG.exception("task mutation failed")
            return self._json(
                {"ok": False, "error": f"操作失败：{type(exc).__name__}"}, status=500
            )
        if updated is None:
            return self._json({"ok": False, "error": "任务不存在"}, status=404)
        return self._json(
            {
                "ok": True,
                "task": serialize_task(updated, datetime.now(SHANGHAI)),
                "next_task": (
                    serialize_task(next_task, datetime.now(SHANGHAI))
                    if next_task and not next_task.get("cleared_at") else None
                ),
                **extra,
            }
        )


def make_server(
    ctx: AppContext, host: str = "127.0.0.1", port: int = 8765
) -> NoticeHTTPServer:
    # Compatibility migration: older builds copied an event deadline onto the
    # linked preparation task.  Prep is estimate-only now, so remove those
    # legacy deadlines once at server start (idempotent; does not touch events).
    try:
        removed = event_prep.clear_prep_deadlines(ctx.store)
        if removed:
            LOG.info("cleared legacy prep deadlines: %s", ", ".join(removed))
    except Exception:
        LOG.exception("clearing legacy prep deadlines failed")
    try:
        created = daily_instances.ensure_daily_occurrences(ctx.store)
        if created:
            LOG.info("materialized daily occurrences: %d", len(created))
    except Exception:
        LOG.exception("daily occurrence materialization failed")
    server = NoticeHTTPServer((host, port), ctx)
    actual_port = int(server.server_address[1])
    ctx.runtime.update(port=actual_port)
    return server
