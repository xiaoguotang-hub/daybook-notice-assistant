"""An independent, non-activating Win32 overlay for the WeChat capture phase."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import sys
import threading
import time

from .reading_art import HEIGHT, WIDTH, render_notice


def placement(work, dpi):
    """Keep the notice low on the WeChat monitor, clear of the taskbar."""
    left, top, right, bottom = work
    width, height = right - left, bottom - top
    scale = min(max(1, dpi / 96), (width - 24) / WIDTH, max(.80, height / 810))
    if scale <= 0:
        raise ValueError("Invalid work area")
    x = left + (width - round(WIDTH * scale)) // 2
    y = max(top, bottom - round((HEIGHT + 12) * scale))
    return (x, y), scale


def _exclude(hwnd):
    # Earlier versions may replace an excluded window with an opaque black box.
    if sys.getwindowsversion().build < 19041:
        return False
    user = ctypes.WinDLL("user32")
    handle = wintypes.HWND(hwnd)
    value = wintypes.DWORD()
    return bool(user.SetWindowDisplayAffinity(handle, 0x11)
                and user.GetWindowDisplayAffinity(handle, ctypes.byref(value))
                and value.value == 0x11)


def _paint(hwnd, point, image):
    import win32con as c
    import win32gui as gui

    create = ctypes.WinDLL("gdi32").CreateBitmap
    create.restype = wintypes.HBITMAP
    bitmap = create(image.width, image.height, 1, 32, image.tobytes("raw", "BGRX"))
    if not bitmap:
        raise OSError("CreateBitmap")
    try:
        dc = gui.CreateCompatibleDC(0)
        try:
            old = gui.SelectObject(dc, bitmap)
            try:
                # No per-pixel alpha. WS_EX_LAYERED + TRANSPARENT lets input pass through.
                gui.UpdateLayeredWindow(hwnd, 0, point, image.size, dc, (0, 0), 0,
                                        (c.AC_SRC_OVER, 0, 255, 0), c.ULW_ALPHA)
            finally:
                gui.SelectObject(dc, old)
        finally:
            gui.DeleteDC(dc)
    finally:
        gui.DeleteObject(bitmap)


class ReadingNotice:
    """Only the message-pump thread creates, updates and destroys the window."""

    def __init__(self):
        self._wake = threading.Event()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._hidden = threading.Event()
        self._pause = threading.Event()
        self._thread = None
        self._hwnd = None
        self._excluded = False
        self._progress = ("rhine", 1, 1, False)
        self._last_seen = time.monotonic()

    def update(self, theme, number, total, retry):
        self._progress = (theme, number, total, retry)
        self._wake.set()

    def show(self, main, work):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, args=(main, work),
                                        name="DaybookReadingNotice", daemon=True)
        try:
            self._thread.start()
        except RuntimeError:
            logging.warning("reading_notice_thread_unavailable")
            return
        if not self._ready.wait(1.5):
            self.close()

    def grab(self, capture):
        """For older Windows builds, briefly hide and flush before grabbing."""
        self._last_seen = time.monotonic()
        if self._excluded or not self._hwnd:
            return capture()
        self._pause.set()
        self._wake.set()
        try:
            if not self._hidden.wait(1):
                self.close()
                if self._hwnd:
                    raise RuntimeError("WeChat capture could not exclude the reading notice")
            return capture()
        finally:
            self._pause.clear()
            self._wake.set()

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _run(self, main, work):
        try:
            import win32con as c
            import win32gui as gui

            get_dpi = getattr(ctypes.windll.user32, "GetDpiForWindow", None)
            dpi = get_dpi(wintypes.HWND(main)) if get_dpi else 96
            point, scale = placement(work, dpi)
            style = (c.WS_EX_LAYERED | c.WS_EX_TOPMOST | c.WS_EX_TOOLWINDOW
                     | c.WS_EX_NOACTIVATE | c.WS_EX_TRANSPARENT)
            hwnd = gui.CreateWindowEx(style, "STATIC", "DAYBOOK · 微信读取提示",
                                      c.WS_POPUP, *point, 0, 0, 0, 0, 0, None)
            self._hwnd = hwnd
            try:
                self._excluded = _exclude(hwnd)
            except (AttributeError, OSError):
                self._excluded = False
            drawn = None
            while not self._stop.is_set() and time.monotonic() - self._last_seen < 90:
                self._wake.clear()
                if gui.PumpWaitingMessages() or not gui.IsWindow(hwnd):
                    break
                if self._pause.is_set():
                    if not self._hidden.is_set():
                        gui.ShowWindow(hwnd, c.SW_HIDE)
                        ctypes.windll.dwmapi.DwmFlush()
                        self._hidden.set()
                else:
                    # The next grab may arrive while leaving the last pause.
                    # Recheck after clearing the acknowledgement, before showing.
                    self._hidden.clear()
                    if self._pause.is_set():
                        continue
                    progress = self._progress
                    if progress != drawn:
                        _paint(hwnd, point, render_notice(*progress, scale=scale))
                        drawn = progress
                    if not self._stop.is_set() and not gui.IsWindowVisible(hwnd):
                        gui.SetWindowPos(hwnd, c.HWND_TOPMOST, 0, 0, 0, 0,
                                         c.SWP_NOMOVE | c.SWP_NOSIZE | c.SWP_NOACTIVATE | c.SWP_SHOWWINDOW)
                    self._ready.set()
                self._wake.wait(.10)
        except Exception as exc:
            # The app's existing in-window banner remains available.
            logging.warning("reading_notice_unavailable type=%s", type(exc).__name__)
        finally:
            try:
                if self._hwnd and gui.IsWindow(self._hwnd):
                    gui.DestroyWindow(self._hwnd)
            finally:
                self._hwnd = None
                self._hidden.set()
                self._ready.set()
