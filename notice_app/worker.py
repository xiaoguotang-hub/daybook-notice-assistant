"""Sync on Windows logon and explicit requests only.

There is no timer, idle probe, retry loop or directory polling.  A worker
starts one cycle for a new Windows logon session (tracked in app_meta), then
waits until the user triggers a manual sync or stops the process.  QQ and
visual WeChat sources share the same single cycle.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from .logon import windows_logon_id
from .runtime import RuntimeState
from .store import Store, now_iso
from .sync import SyncService
from .visual import is_visual

MANUAL_SCREEN_READY_TIMEOUT = 10.0
# At logon the Task Scheduler starts us before WeChat has finished its own
# startup. Real boot: daemon at 21:10:24, WeChat main window at 21:10:40;
# the previous 10 s ready timeout killed the automatic visual attempt at
# 21:10:49. Wait longer for this one automatic cycle only; manual sync keeps
# the short timeout. This is still a single attempt, not a retry loop.
LOGON_SCREEN_READY_TIMEOUT = 120.0


class SyncWorker(threading.Thread):
    def __init__(
        self,
        store: Store,
        service: SyncService,
        runtime: RuntimeState,
        *,
        screen_factory: Callable[[threading.Event], Any] | None = None,
    ):
        super().__init__(name="notice-sync-worker", daemon=True)
        self.store = store
        self.service = service
        self.runtime = runtime
        self._screen_factory = screen_factory
        self._wake = threading.Condition()
        self.manual_only = False
        self._pending = None
        self._stopping = False
        self._idle = threading.Event()
        self._visual_stop = threading.Event()
        self._active_screen = None
        self._screen_ready_timeout = MANUAL_SCREEN_READY_TIMEOUT

    # ── wake / stop controls (called by the local HTTP server) ──────────────

    def trigger(self, scope="all") -> bool:
        with self._wake:
            if self._stopping or not self._idle.is_set() or self._pending:
                return False
            self._pending = scope
            self._idle.clear()
            self._wake.notify_all()
            return True

    def stop(self) -> None:
        with self._wake:
            self._stopping = True
            self._wake.notify_all()

    def stop_visual(self) -> None:
        """Ask a running screen capture to stop at its next safe checkpoint."""

        self._visual_stop.set()
        screen = self._active_screen
        self.runtime.update(visual_stop_requested=True)
        if screen is not None:
            cancel = getattr(screen, "cancel", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception:
                    pass

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Test helper: wait until the worker is waiting for the next request."""

        return self._idle.wait(timeout)

    # ── scheduling ──────────────────────────────────────────────────────────

    def _claim_logon(self) -> bool:
        try:
            stamp = windows_logon_id()
            if stamp:
                return self.store.claim_qq_logon(stamp)
        except Exception:
            # A failed marker write must never turn a restart into another read.
            pass
        self.runtime.update(qq_logon_warning="无法确认本次 Windows 登录，已切换为手动同步。")
        return False

    def _new_screen(self):
        if self._screen_factory is not None:
            screen = self._screen_factory(self._visual_stop)
        else:
            from .wechat_screen import WeChatScreen

            screen = WeChatScreen(
                stop_event=self._visual_stop, ready_timeout=self._screen_ready_timeout
            )
        self._active_screen = screen
        return screen

    def run(self) -> None:
        self.runtime.update(worker_running=True, phase="starting", started_at=now_iso())
        try:
            # A new interactive Windows logon → one automatic cycle. A daemon
            # restart in the same logon session → manual only.
            if not self.manual_only and self._claim_logon():
                self._screen_ready_timeout = LOGON_SCREEN_READY_TIMEOUT
                try:
                    self._run_cycle(include_qq=True)
                finally:
                    self._screen_ready_timeout = MANUAL_SCREEN_READY_TIMEOUT
            else:
                self.runtime.update(phase="manual", exporter=self.service.exporter.describe())

            while True:
                with self._wake:
                    self._idle.set()
                    while not self._pending and not self._stopping:
                        self._wake.wait()
                    self._idle.clear()
                    if self._stopping:
                        break
                    scope, self._pending = self._pending, None
                if scope == "all":
                    self._run_cycle(include_qq=True)
                else:
                    self._run_cycle(include_qq=scope=="qq_review", scope=scope)
        finally:
            self._idle.set()
            self._active_screen = None
            self.runtime.update(
                worker_running=False,
                phase="stopped",
                syncing=False,
                visual_stop_requested=False,
            )

    # ── one cycle ──────────────────────────────────────────────────────────

    def _run_cycle(self, *, include_qq: bool, scope="all") -> None:
        syncing = False
        error = None
        result_fields: dict[str, Any] = {}
        phase = "manual"
        try:
            self._visual_stop.clear()
            self.runtime.update(
                exporter=self.service.exporter.describe(),
                visual_stop_requested=False,
                visual_progress="",
                last_error=None,
            )
            sources = self.store.list_sources(enabled_only=True)
            has_visual = scope != "qq_review" and any(is_visual(source) for source in sources)
            if not sources:
                phase = "waiting_for_sources"
            elif not include_qq and not has_visual:
                # Kept for callers that explicitly request a WeChat-only pass.
                phase = "manual"
            else:
                syncing = True
                self.runtime.update(
                    syncing=True,
                    phase="syncing",
                    last_cycle_started_at=now_iso(),
                    active_scope=scope,
                    last_summaries=[],
                    visual_progress="",
                    last_error=None,
                )

                def report_progress(text: str) -> None:
                    self.runtime.update(visual_progress=text)

                results = self.service.sync_all(
                    include_qq=include_qq,
                    **({"scope": scope} if scope != "all" else {}),
                    visual_screen_factory=self._new_screen if has_visual else None,
                    progress=report_progress if has_visual else None,
                )
                result_fields["last_summaries"] = [result.as_dict() for result in results]
                failures = [result for result in results if not result.ok]
                if failures:
                    first = failures[0]
                    error = (
                        f"{len(failures)} 个群同步失败：{first.conversation_name} — "
                        f"{first.error_message or first.error_code}"
                    )
        except Exception as exc:
            error = f"同步线程异常：{type(exc).__name__}"
        finally:
            self._active_screen = None
            if syncing:
                result_fields["last_cycle_finished_at"] = now_iso()
            if syncing or error:
                result_fields["last_error"] = error
            self.runtime.update(
                syncing=False,
                phase="error" if error else phase,
                visual_stop_requested=False,
                visual_progress="",
                **result_fields,
            )
