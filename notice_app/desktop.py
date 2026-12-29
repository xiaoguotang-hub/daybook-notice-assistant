"""Native desktop shell for DAYBOOK (Windows WebView2 via pywebview).

Double-clicking Daybook.exe opens a real application window, not a browser tab.
The local HTTP service keeps its existing data model; it can be the scheduled
background daemon (attach to it) or be started as a background child process.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .paths import PROJECT_ROOT, resource_root

LOG = logging.getLogger("notice_app.desktop")
WINDOW_TITLE = "DAYBOOK 通知助手"
DEFAULT_PORT = 8765
WINDOW_SIZE = (1320, 880)
WINDOW_MIN_SIZE = (960, 620)
WINDOW_BACKGROUND = "#f4efe6"
WINDOW_CAPTION_COLOR = 0x00E6EFF4  # COLORREF (BGR) for #f4efe6
WINDOW_CAPTION_TEXT = 0x0020282B  # COLORREF for #2b2820
WINDOW_BORDER_COLOR = 0x00B1CBD4  # COLORREF for #d4cbb1
APP_USER_MODEL_ID = "Daybook.NoticeAssistant.Desktop"


def _setup_logging() -> None:
    if LOG.handlers:
        return
    try:
        log_dir = PROJECT_ROOT / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            log_dir / "desktop.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        LOG.addHandler(handler)
        LOG.setLevel(logging.INFO)
    except OSError:
        pass


def _port() -> int:
    try:
        return int(os.environ.get("NOTICE_ASSISTANT_PORT", DEFAULT_PORT))
    except (TypeError, ValueError):
        return DEFAULT_PORT


def _service_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/"


def _health(port: int, timeout: float = 0.8) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(_service_url(port) + "api/health", timeout=timeout) as response:
            payload = json.load(response)
        if isinstance(payload, dict) and payload.get("service") == "notice-assistant":
            return payload
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return None


def _spawn_daemon(port: int) -> subprocess.Popen[bytes] | None:
    if getattr(sys, "frozen", False):
        argv = [sys.executable, "daemon", "--port", str(port)]
    else:
        argv = [sys.executable, "-m", "notice_app", "daemon", "--port", str(port)]
    env = os.environ.copy()
    env["NOTICE_ASSISTANT_PORT"] = str(port)
    kwargs: dict[str, Any] = {
        "cwd": str(PROJECT_ROOT),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    try:
        return subprocess.Popen(argv, **kwargs)
    except OSError:
        LOG.exception("could not spawn background daemon")
        return None


def ensure_service(port: int, timeout: float = 35.0) -> tuple[bool, subprocess.Popen[bytes] | None]:
    """Return (ready, spawned_child). Attach to an existing daemon first."""
    if _health(port):
        return True, None
    child = _spawn_daemon(port)
    if child is None:
        return False, None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _health(port, 0.6):
            return True, child
        if child.poll() is not None:
            # Another instance may have won the race; look once more.
            if _health(port):
                return True, None
            LOG.error("background daemon exited early code=%s", child.returncode)
            return False, child
        time.sleep(0.25)
    LOG.error("background daemon did not become healthy within %.0fs", timeout)
    return False, child


def _message_box(message: str, *, error: bool = True) -> None:
    """Native Windows message box: safe even when window creation fails."""
    try:
        if os.name == "nt":
            import ctypes

            flags = 0x10 if error else 0x40  # MB_ICONERROR / MB_ICONINFORMATION
            ctypes.windll.user32.MessageBoxW(0, str(message), WINDOW_TITLE, flags)
            return
    except Exception:
        pass
    LOG.error(message)


def _focus_existing_window() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _icon_path() -> Path:
    return resource_root() / "notice_app" / "web" / "assets" / "daybook.ico"


def _window_size(webview_module: Any) -> tuple[int, int, tuple[int, int]]:
    """Fit the default window to the current screen (logical pixels)."""
    width, height = WINDOW_SIZE
    min_width, min_height = WINDOW_MIN_SIZE
    try:
        screen = webview_module.screens[0]
        scale = float(getattr(screen, "scale", 1.0) or 1.0)
        logical_width = float(screen.width) / scale
        logical_height = float(screen.height) / scale
        width = min(width, max(900, int(logical_width * 0.90)))
        height = min(height, max(620, int(logical_height * 0.86)))
        min_width = min(min_width, width)
        min_height = min(min_height, height)
    except Exception:
        pass
    return width, height, (min_width, min_height)


def _style_native_titlebar(
    hwnd: int,
    *,
    caption: int | None = None,
    text: int | None = None,
    border: int | None = None,
) -> bool:
    """DWM caption tint: avoid the default black titlebar under dark Windows."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        import ctypes

        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
        ok = True
        # 20: use dark mode; 35/36: caption/text colour; 34: border colour.
        for attribute, value in (
            (20, 0),
            (35, WINDOW_CAPTION_COLOR if caption is None else caption),
            (36, WINDOW_CAPTION_TEXT if text is None else text),
            (34, WINDOW_BORDER_COLOR if border is None else border),
        ):
            raw = ctypes.c_uint(value)
            result = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), attribute, ctypes.byref(raw), ctypes.sizeof(raw)
            )
            if result != 0:
                ok = False
        return ok
    except Exception:
        LOG.exception("native titlebar styling failed")
        return False


def _apply_native_chrome_when_ready() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            hwnd = user32.FindWindowW(None, WINDOW_TITLE)
            if hwnd:
                _style_native_titlebar(int(hwnd))
                return
            time.sleep(0.12)
    except Exception:
        LOG.exception("waiting for native window failed")


def _set_app_user_model_id() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _colorref(value: str) -> int | None:
    """#rrggbb -> Windows COLORREF (0x00bbggrr); invalid values return None."""
    text = str(value or "").strip()
    if len(text) == 7 and text.startswith("#"):
        try:
            red, green, blue = int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16)
        except ValueError:
            return None
        return red | (green << 8) | (blue << 16)
    return None


class TitlebarApi:
    """JS API exposed to desktop-shell.js so the caption follows the theme."""

    def __init__(self) -> None:
        self.last: dict[str, str] | None = None

    def set_titlebar_theme(self, theme: str, bg: str, text: str, border: str) -> bool:
        if os.name != "nt":
            return False
        caption_color, text_color, border_color = _colorref(bg), _colorref(text), _colorref(border)
        if caption_color is None or text_color is None or border_color is None:
            return False
        try:
            import ctypes

            hwnd = ctypes.windll.user32.FindWindowW(None, WINDOW_TITLE)
            if not hwnd:
                return False
            ok = _style_native_titlebar(
                int(hwnd), caption=caption_color, text=text_color, border=border_color
            )
            if ok:
                self.last = {"theme": str(theme), "bg": str(bg), "text": str(text), "border": str(border)}
                LOG.info("titlebar theme=%s bg=%s", theme, bg)
            return ok
        except Exception:
            LOG.exception("titlebar theme update failed")
            return False


def run_desktop() -> int:
    """Open the standalone DAYBOOK window; returns a process exit code."""
    _setup_logging()
    try:
        os.chdir(PROJECT_ROOT)
    except OSError:
        pass
    try:
        from .cli import _load_environment

        _load_environment()
    except Exception:
        LOG.exception("environment load failed in desktop entry")
    if _focus_existing_window():
        return 0
    if getattr(sys, "frozen", False) and any(ord(ch) > 127 for ch in str(PROJECT_ROOT)):
        # pythonnet's CLR loader in the frozen WebView2 host misreads non-ASCII
        # install paths. Prefer a clear instruction over a startup traceback.
        _message_box(
            "DAYBOOK 的原生桌面窗口暂不支持含中文的安装路径。\n"
            "请把整个 Daybook 文件夹移到英文路径（例如 C:\\DAYBOOK）后再双击。\n"
            "临时备用：Daybook.exe open 可用浏览器打开。"
        )
        return 1
    try:
        import webview
    except Exception as exc:
        LOG.exception("webview import failed")
        _message_box(
            "DAYBOOK 的桌面窗口组件没有正确加载，无法打开界面。\n"
            "请重新解压完整的 exe 包（Daybook.exe 与 _internal 同目录），再试一次。\n"
            f"详情：{type(exc).__name__}"
        )
        return 1
    port = _port()
    if _health(port) is None:
        ready, _child = ensure_service(port)
        if not ready:
            _message_box(
                "DAYBOOK 的本地服务没有启动成功。\n"
                f"端口：{port}。可能被其他程序占用，或 logs\\daemon.log 有错误。\n"
                "请确认 Daybook.exe 与 _internal 在同一目录后再试。"
            )
            return 1
    try:
        storage = PROJECT_ROOT / "data" / "webview"
        storage.mkdir(parents=True, exist_ok=True)
        icon = _icon_path()
        width, height, min_size = _window_size(webview)
        _set_app_user_model_id()
        webview.create_window(
            WINDOW_TITLE,
            _service_url(port),
            width=width,
            height=height,
            min_size=min_size,
            resizable=True,
            background_color=WINDOW_BACKGROUND,
            js_api=TitlebarApi(),
        )
        threading.Thread(target=_apply_native_chrome_when_ready, daemon=True).start()
        webview.start(
            icon=str(icon) if icon.exists() else None,
            private_mode=False,
            storage_path=str(storage),
            debug=False,
        )
        return 0
    except Exception:
        LOG.exception("desktop window failed")
        _message_box(
            "打开 DAYBOOK 桌面窗口失败。\n"
            "请确认系统已安装 Microsoft Edge WebView2 Runtime（Windows 11 通常自带）。\n"
            "可查看 logs\\desktop.log 获取详情；也可运行 `Daybook.exe open` 用浏览器打开备用界面。"
        )
        return 1
