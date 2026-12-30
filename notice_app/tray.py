"""Windows notification-area (system tray) controller for the DAYBOOK shell."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .paths import resource_root


class TrayController:
    """A small pystray icon with state-aware tooltip and basic actions.

    ``open_window`` and ``request_exit`` are supplied by the desktop shell so
    this module stays independent from pywebview and the embedded server.
    """

    def __init__(
        self,
        port: int,
        *,
        open_window: Callable[[], None],
        request_exit: Callable[[], None],
        icon_path: str | Path | None = None,
        poll_seconds: float = 4.0,
        initial_visible: bool = True,
    ) -> None:
        self.port = int(port)
        self.open_window = open_window
        self.request_exit = request_exit
        self.icon_path = Path(icon_path) if icon_path else (
            resource_root() / "notice_app" / "web" / "assets" / "daybook.ico"
        )
        self.poll_seconds = poll_seconds
        self._want_visible = bool(initial_visible)
        self._icon: Any = None
        self._stop = threading.Event()
        self._poller: threading.Thread | None = None
        self._review_count = 0
        self._title = "DAYBOOK 通知助手"

    # ---- URLs / HTTP -------------------------------------------------
    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def _state(self) -> dict[str, Any] | None:
        try:
            with urllib.request.urlopen(self._url("/api/state?light=1"), timeout=1.5) as response:
                payload = json.load(response)
            return payload if isinstance(payload, dict) else None
        except (OSError, ValueError, urllib.error.URLError):
            return None

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            self._url(path),
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)

    # ---- pystray callbacks ------------------------------------------
    def _on_open(self, icon: Any = None, item: Any = None) -> None:
        self.open_window()

    def _on_sync(self, icon: Any = None, item: Any = None) -> None:
        try:
            self._post("/api/sync", {"scope": "all"})
            self._notify("已请求立即同步已启用的群")
        except Exception as exc:  # called from pystray's thread: never crash it
            self._notify(f"立即同步请求失败：{type(exc).__name__}")
        self._refresh_title()

    def _on_exit(self, icon: Any = None, item: Any = None) -> None:
        self.request_exit()

    def _notify(self, message: str) -> None:
        if self._icon is None:
            return
        try:
            self._icon.notify(message[:200], "DAYBOOK 通知助手")
        except Exception:
            pass

    # ---- menu / icon -------------------------------------------------
    def _make_menu(self) -> Any:
        import pystray

        return pystray.Menu(
            pystray.MenuItem("打开主界面", self._on_open, default=True),
            pystray.MenuItem("立即同步", self._on_sync),
            pystray.MenuItem(
                lambda item: f"待确认 {self._review_count} 条",
                self._on_open,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 DAYBOOK（彻底退出）", self._on_exit),
        )

    def start(self) -> None:
        from PIL import Image
        import pystray

        with Image.open(self.icon_path) as image:
            image = image.convert("RGBA")
        self._icon = pystray.Icon(
            "daybook", image, "DAYBOOK 通知助手", self._make_menu()
        )
        # On Windows setting visible before pystray creates its HWND silently
        # drops NIM_ADD but caches visible=True. Gate the poller on setup too.
        ready = threading.Event()
        errors = []

        def on_ready(icon):
            try:
                if not self._stop.is_set():
                    icon.visible = self._want_visible
            except Exception as exc:
                errors.append(exc)
            finally:
                ready.set()

        self._icon.run_detached(setup=on_ready)
        if not ready.wait(5) or errors:
            self.stop()
            if errors:
                raise RuntimeError("Tray initialization failed") from errors[0]
            raise TimeoutError("Tray setup timed out")
        self._poller = threading.Thread(target=self._poll_loop, name="daybook-tray-status", daemon=True)
        self._poller.start()

    def stop(self) -> None:
        self._stop.set()
        icon, self._icon = self._icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    # ---- status snapshot --------------------------------------------
    def _apply_state(self, payload: dict[str, Any] | None) -> str:
        if not payload:
            self._title = "DAYBOOK 通知助手"
            return self._title
        runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        prefs = payload.get("desktop_preferences") if isinstance(payload.get("desktop_preferences"), dict) else {}
        if isinstance(prefs.get("show_tray"), bool):
            self._want_visible = prefs["show_tray"]
        tasks = payload.get("tasks") if isinstance(payload.get("tasks"), list) else []
        self._review_count = sum(
            1 for task in tasks
            if isinstance(task, dict)
            and task.get("user_status") == "open"
            and task.get("display_status") == "needs_review"
        )
        if runtime.get("syncing"):
            title = "DAYBOOK · 正在同步…"
        elif runtime.get("last_error"):
            message = " ".join(str(runtime.get("last_error")).split())[:90]
            title = f"DAYBOOK · 同步异常：{message}"
        elif self._review_count:
            title = f"DAYBOOK · 待确认 {self._review_count} 条"
        else:
            title = "DAYBOOK · 正常待命"
        self._title = title[:127]
        return self._title

    def _refresh_title(self) -> None:
        icon = self._icon
        if icon is None:
            return
        try:
            icon.title = self._title
            if icon.visible != self._want_visible:
                icon.visible = self._want_visible
            icon.update_menu()
        except Exception:
            pass

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            title = self._apply_state(self._state())
            self._refresh_title()
            if self._stop.wait(self.poll_seconds):
                break
