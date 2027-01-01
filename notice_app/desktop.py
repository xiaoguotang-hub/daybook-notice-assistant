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

from . import desktop_preferences as desktop_prefs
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


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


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


def _pid_alive(pid: int | None) -> bool:
    """Return whether a Windows PID is still alive."""
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            open_process = kernel32.OpenProcess
            open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            open_process.restype = wintypes.HANDLE
            get_exit = kernel32.GetExitCodeProcess
            get_exit.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            get_exit.restype = wintypes.BOOL
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = [wintypes.HANDLE]
            close_handle.restype = wintypes.BOOL
            handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                return bool(get_exit(handle, ctypes.byref(code)) and code.value == 259)
            finally:
                close_handle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _listening_pids(port: int) -> set[int]:
    """Best-effort fallback when an older daemon lacks the pid in /api/health."""
    if os.name != "nt":
        return set()
    try:
        output = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True, text=True, encoding="mbcs", errors="ignore",
            timeout=6, creationflags=_no_window(),
        ).stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return set()
    pids: set[int] = set()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP" or "LISTEN" not in line.upper():
            continue
        if parts[1].rsplit(":", 1)[-1] != str(port):
            continue
        if parts[-1].isdigit():
            pids.add(int(parts[-1]))
    return pids


def _request_service_shutdown(port: int) -> bool:
    try:
        request = urllib.request.Request(
            _service_url(port) + "api/shutdown",
            data=b'{"source":"desktop-exit"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=1.5) as response:
            return 200 <= int(getattr(response, "status", 200)) < 300
    except (OSError, ValueError, urllib.error.URLError):
        return False


def _shutdown_daemon(port: int, child: subprocess.Popen[bytes] | None = None, timeout: float = 12.0) -> None:
    """Request a clean exit. Only the retained Popen handle establishes ownership."""
    if child is not None and child.poll() is not None:
        return
    health = _health(port)
    if health and (child is None or health.get("pid") in (None, child.pid)):
        _request_service_shutdown(port)
    if child is None:
        # Never kill unrelated listeners or trust PIDs supplied by a local HTTP response.
        return
    try:
        child.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        LOG.warning("DAYBOOK child did not shut down in time")
        child.terminate()
        child.wait(timeout=3)


def _ask_close_choice() -> tuple[str | None, bool]:
    """Native two-choice close prompt with a remember checkbox.

    Returns (choice, remember), where choice is ``tray``, ``exit`` or None.
    If TaskDialogIndirect is unavailable, a plain MessageBoxW is used.
    """
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class TASKDIALOG_BUTTON(ctypes.Structure):
                _pack_ = 1
                _fields_ = [
                    ("nButtonID", ctypes.c_int),
                    ("pszButtonText", wintypes.LPCWSTR),
                ]

            class TASKDIALOGCONFIG(ctypes.Structure):
                _pack_ = 1
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("hwndParent", wintypes.HWND),
                    ("hInstance", wintypes.HINSTANCE),
                    ("dwFlags", wintypes.DWORD),
                    ("dwCommonButtons", wintypes.UINT),
                    ("pszWindowTitle", wintypes.LPCWSTR),
                    ("mainIcon", ctypes.c_void_p),
                    ("pszMainInstruction", wintypes.LPCWSTR),
                    ("pszContent", wintypes.LPCWSTR),
                    ("cButtons", wintypes.UINT),
                    ("pButtons", ctypes.POINTER(TASKDIALOG_BUTTON)),
                    ("nDefaultButton", ctypes.c_int),
                    ("cRadioButtons", wintypes.UINT),
                    ("pRadioButtons", ctypes.POINTER(TASKDIALOG_BUTTON)),
                    ("nDefaultRadioButton", ctypes.c_int),
                    ("pszVerificationText", wintypes.LPCWSTR),
                    ("pszExpandedInformation", wintypes.LPCWSTR),
                    ("pszExpandedControlText", wintypes.LPCWSTR),
                    ("pszCollapsedControlText", wintypes.LPCWSTR),
                    ("footerIcon", ctypes.c_void_p),
                    ("pszFooter", wintypes.LPCWSTR),
                    ("pfCallback", ctypes.c_void_p),
                    ("lpCallbackData", ctypes.c_ssize_t),
                    ("cxWidth", wintypes.UINT),
                ]

            buttons = (TASKDIALOG_BUTTON * 2)()
            buttons[0].nButtonID = 100
            buttons[0].pszButtonText = "最小化到后台运行"
            buttons[1].nButtonID = 101
            buttons[1].pszButtonText = "退出 DAYBOOK"
            config = TASKDIALOGCONFIG()
            config.cbSize = ctypes.sizeof(config)
            config.hwndParent = ctypes.windll.user32.FindWindowW(None, WINDOW_TITLE) or None
            config.dwFlags = 0x0008 | 0x1000  # allow cancellation + relative to parent
            config.dwCommonButtons = 0x0008  # cancel
            config.pszWindowTitle = WINDOW_TITLE
            config.pszMainInstruction = "关闭 DAYBOOK 时怎么做？"
            config.pszContent = (
                "最小化到后台运行：隐藏窗口并保留托盘图标，同步与提醒继续。\n"
                "退出进程：结束 DAYBOOK 的全部进程并停止本地服务。"
            )
            config.cButtons = 2
            config.pButtons = ctypes.cast(buttons, ctypes.POINTER(TASKDIALOG_BUTTON))
            config.nDefaultButton = 100
            config.pszVerificationText = "记住我的选择，以后不再询问"
            config.pszFooter = "之后可在 设置 → 常规配置 → 窗口与托盘 中修改。"
            button = ctypes.c_int()
            checked = ctypes.c_int()
            fn = ctypes.windll.comctl32.TaskDialogIndirect
            fn.argtypes = [
                ctypes.POINTER(TASKDIALOGCONFIG), ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ]
            fn.restype = ctypes.c_long
            result = fn(ctypes.byref(config), ctypes.byref(button), None, ctypes.byref(checked))
            if result == 0:
                return {100: "tray", 101: "exit"}.get(button.value), bool(checked.value)
            LOG.warning("TaskDialogIndirect failed hr=%s", result)
        except Exception:
            LOG.exception("close choice TaskDialog failed; using MessageBoxW")
        try:
            import ctypes

            picked = ctypes.windll.user32.MessageBoxW(
                0,
                "关闭 DAYBOOK 时怎么做？\n\n是：最小化到后台运行\n否：退出进程\n取消：不关闭",
                WINDOW_TITLE,
                0x0003 | 0x0020 | 0x00010000,  # YESNOCANCEL | ICONQUESTION | SETFOREGROUND
            )
            if picked == 6:
                return "tray", False
            if picked == 7:
                return "exit", False
        except Exception:
            LOG.exception("close choice fallback dialog failed")
    return None, False


def _resolve_close_action(
    prefs: dict[str, Any],
    *,
    tray_available: bool,
    ask: Any = None,
    save: Any = None,
) -> str | None:
    """Translate persisted preferences into tray / exit / None (cancel)."""
    if not tray_available or not prefs.get("show_tray", True):
        return "exit"
    action = prefs.get("close_action", "ask")
    if action == "ask":
        choice, remember = (ask or _ask_close_choice)()
        if choice is None:
            return None
        if remember:
            try:
                (save or desktop_prefs.save_preferences)({"close_action": choice})
            except Exception:
                LOG.exception("could not remember close choice")
        action = choice
    return "tray" if action == "tray" else "exit"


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
    port = _port()
    daemon_child = None
    if _health(port) is None:
        ready, daemon_child = ensure_service(port)
        if not ready:
            _shutdown_daemon(port, daemon_child)
            _message_box(
                "DAYBOOK 的本地服务没有启动成功。\n"
                f"端口：{port}。可能被其他程序占用，或 logs\\daemon.log 有错误。\n"
                "请确认 Daybook.exe 与 _internal 在同一目录后再试。"
            )
            return 1
    tray = None
    browser_started = False
    try:
        # The packaged EXE requests UTF-8 path handling on Windows 10 1903+.
        # Older CLR loaders may fail before raising a Python exception.
        if (os.name == "nt" and getattr(sys, "frozen", False)
                and not str(PROJECT_ROOT).isascii()):
            import ctypes
            if ctypes.windll.kernel32.GetACP() != 65001:
                raise RuntimeError("Use local browser for legacy non-ASCII install path")
        import webview

        storage = PROJECT_ROOT / "data" / "webview"
        storage.mkdir(parents=True, exist_ok=True)
        icon = _icon_path()
        width, height, min_size = _window_size(webview)
        _set_app_user_model_id()
        window = webview.create_window(
            WINDOW_TITLE,
            _service_url(port),
            width=width,
            height=height,
            min_size=min_size,
            resizable=True,
            background_color=WINDOW_BACKGROUND,
            js_api=TitlebarApi(),
        )
        if window is None:
            raise RuntimeError("pywebview did not create a window")
        exit_state = {"requested": False}

        def open_window_from_tray():
            try:
                window.show()
                window.restore()
                _focus_existing_window()
            except Exception:
                LOG.exception("restoring window from tray failed")

        def request_exit_from_tray():
            if exit_state["requested"]:
                return
            exit_state["requested"] = True
            try:
                window.destroy()
            except Exception:
                LOG.exception("destroying window from tray failed")

        try:
            from .tray import TrayController

            prefs = desktop_prefs.load_preferences()
            tray = TrayController(
                port,
                open_window=open_window_from_tray,
                request_exit=request_exit_from_tray,
                icon_path=icon,
                initial_visible=bool(prefs.get("show_tray", True)),
            )
            tray.start()
        except Exception:
            # No tray is not a crash: closing the main window then exits the
            # whole application, as required by the no-tray fallback.
            LOG.exception("system tray unavailable; closing window will exit")
            tray = None

        def on_closing():
            if exit_state["requested"]:
                return None
            prefs = desktop_prefs.load_preferences()
            action = _resolve_close_action(prefs, tray_available=tray is not None)
            if action is None:
                return False
            if action == "tray":
                try:
                    window.hide()
                    return False
                except Exception:
                    LOG.exception("hiding window failed; exiting instead")
                    return None
            exit_state["requested"] = True
            return None

        if hasattr(window, "events") and hasattr(window.events, "closing"):
            window.events.closing += on_closing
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
        # Keep the local service alive only when the fallback opens successfully.
        try:
            import webbrowser
            browser_started = bool(webbrowser.open(_service_url(port) + "?mode=browser"))
        except Exception:
            LOG.exception("browser fallback failed")
        if browser_started:
            return 0
        _message_box(
            "打开 DAYBOOK 桌面窗口失败。\n"
            "请确认系统已安装 Microsoft Edge WebView2 Runtime（Windows 11 通常自带）。\n"
            "可查看 logs\\desktop.log 获取详情；也可运行 `Daybook.exe open` 用浏览器打开备用界面。"
        )
        return 1
    finally:
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                LOG.exception("stopping tray failed")
        try:
            if not browser_started:
                _shutdown_daemon(port, daemon_child)
        except Exception:
            LOG.exception("stopping the local daemon failed")
