"""Read-only Windows desktop adapter for the whitelist WeChat groups.

Automatic: Ctrl+F → type a whitelist name → check a 群聊 / 最常使用 result twice → click.
Manual: verify the already open group twice, without searching or clicking.

Every page is taken from the foreground WeChat window and cropped to the
conversation pane.  We never read the left conversation list or use screen
contents as full-screen model input.  If focus leaves the WeChat main window
or the user presses the stop control, later actions refuse to run.
"""
from __future__ import annotations

import asyncio
import ctypes
import io
import math
import os
import re
import tempfile
import threading
import time
import unicodedata
from ctypes import wintypes
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import win32api
import win32con
import win32gui
import win32process
from PIL import Image, ImageFilter, ImageGrab, ImageOps

from .reading_notice import ReadingNotice
from .visual import Interrupted, VisualError, group_key, normalize, valid_title


VK_ESCAPE = 0x1B
VK_CONTROL = 0x11
VK_BACK = 0x08
VK_A = 0x41
VK_F = 0x46
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800

# Fractions of the WeChat client rectangle, in physical pixels (DPI aware).
# They are layout rules, not a stored window handle or absolute coordinate.
CONTENT_LEFT = 0.185
# The header title starts almost exactly at CONTENT_LEFT.  A too-tight
# crop makes OCR drop the first character ("示例团建…" -> "例团建…").
# Start a little left; the sidebar background pixels are harmless because
# header_is_group looks for the exact name + member count in the text.
HEADER_LEFT = 0.17
CONTENT_RIGHT = 0.995
CONTENT_TOP = 0.075
CONTENT_BOTTOM = 0.865
HEADER_TOP = 0.035
HEADER_BOTTOM = 0.075
# At 3840x2160 the 「最常使用」 heading sat at y≈124 while 0.06×2088=125
# clipped it off, so the result matcher saw no group section. Give the
# search crop a little more headroom than the old 2560x1600 calibration.
SEARCH_TOP = 0.04
SEARCH_BOTTOM = 0.55
SEARCH_LEFT = 0.0
SEARCH_RIGHT = 0.45
WINDOW_TITLES = {"微信", "wechat", "weixin"}
TARGET_CLIENT_SIZE = (2561, 1529)

# Calibrated/validated on real 理论 and 示例 screenshots with the boundary
# tolerant merge: 20 notches per step gave 9–14 lines of real overlap.
# (A 15-notch spaced attempt did not improve the first page transition in
# the next live run, so keep the measured 20-notch step.)
WHEEL_NOTCHES = 16


def wheel_notches_for_visible_lines(visible_lines: int) -> int:
    """Scale the wheel scroll to the number of OCR lines on the latest page.

    A fixed 16 notches was tuned on 2561×1529. On 1280×720 probe (11 lines on
    screen): step 5 → shared 0 lines, step 4 → 2, step 3 → 6. Keep roughly
    one third of the visible lines as overlap; at least 2: it is the merge
    minimum and avoids page gaps on small panes.
    """

    if visible_lines <= 0:
        return WHEEL_NOTCHES
    return max(2, min(WHEEL_NOTCHES, max(2, int(visible_lines * 0.3))))
_ULONG_PTR = ctypes.c_size_t


@dataclass(frozen=True)
class OcrLine:
    text: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2


@dataclass(frozen=True)
class ChatLayout:
    """Ratios of the conversation pane, learned from a real window screenshot."""

    content_left: float = CONTENT_LEFT
    content_top: float = CONTENT_TOP
    content_right: float = CONTENT_RIGHT
    content_bottom: float = CONTENT_BOTTOM
    header_left: float = HEADER_LEFT
    header_top: float = HEADER_TOP
    header_right: float = CONTENT_LEFT + 0.35
    header_bottom: float = HEADER_BOTTOM
    source: str = "default"


def fit_client_to_work_area(
    client_w: int, client_h: int, outer_w: int, outer_h: int,
    work_area: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    """Largest validated-ish client that fits this monitor's work area.

    The 2561×1529 geometry is only a *cap* (it was the original calibration
    window), never a requirement. Smaller displays keep the whole window on
    screen and the layout ratios are calibrated from the real screenshot.
    """
    work_left, work_top, work_right, work_bottom = work_area
    work_w, work_h = max(1, work_right - work_left), max(1, work_bottom - work_top)
    frame_w, frame_h = max(0, outer_w - client_w), max(0, outer_h - client_h)
    margin = min(28, max(8, min(work_w, work_h) // 32))
    avail_w = max(480, work_w - 2 * margin - frame_w)
    avail_h = max(360, work_h - 2 * margin - frame_h)
    target_w = min(TARGET_CLIENT_SIZE[0], avail_w)
    target_h = min(TARGET_CLIENT_SIZE[1], avail_h)
    x = work_left + max(0, (work_w - (target_w + frame_w)) // 2)
    y = work_top + max(0, (work_h - (target_h + frame_h)) // 2)
    return x, y, target_w, target_h


def _unobstructed_rect(rect, covers, margin=12):
    """Largest usable rectangle in the original client, in screen pixels."""
    choices = {rect}
    for x0, y0, x1, y1 in covers:
        remaining = set()
        for l,t,r,b in choices:
            if x1 <= l or y1 <= t or x0 >= r or y0 >= b:
                remaining.add((l,t,r,b))
                continue
            for option in ((l,t,x0-margin,b), (x1+margin,t,r,b),
                           (l,t,r,y0-margin), (l,y1+margin,r,b)):
                a,c,d,e = option
                if d-a >= 1120 and e-c >= 720:
                    remaining.add(option)
        choices = remaining
        if not choices or len(choices) > 256:
            return None
    return max(choices, key=lambda p: ((p[2]-p[0])*(p[3]-p[1]), p[2]-p[0], -p[1], -p[0]))


def _work_area_for(hwnd: int) -> tuple[int, int, int, int]:
    """Monitor work rectangle (excluding taskbar), physical pixels."""
    try:
        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        monitor = ctypes.windll.user32.MonitorFromWindow(hwnd, 2)  # nearest
        if monitor:
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(info)
            if ctypes.windll.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                work = info.rcWork
                return int(work.left), int(work.top), int(work.right), int(work.bottom)
    except Exception:
        pass
    return 0, 0, int(ctypes.windll.user32.GetSystemMetrics(0)), int(ctypes.windll.user32.GetSystemMetrics(1))


def _strict_title(lines: list[OcrLine], name: str) -> OcrLine | None:
    """Match a whole title, ignoring distant controls but never a nearby suffix."""
    return _title_line(lines, name, partial_count=False)


def _title_line(lines: list[OcrLine], name: str, *, partial_count: bool) -> OcrLine | None:
    """A partial count can locate a crop, but can never authorize a page."""
    key = group_key(name)
    if not key:
        return None
    pattern = re.escape(key) + r"\([1-9][0-9]{0,4}\)"
    ordered = sorted(lines, key=lambda row: row.left)
    matches = []
    for first in ordered:
        height = first.bottom - first.top
        if height <= 0 or not group_key(first.text):
            continue
        baseline = [r for r in ordered if _same_baseline(r, first) and group_key(r.text)]
        i = baseline.index(first)
        if i and first.left - baseline[i-1].right <= height:
            continue
        cluster = [first]
        for other in baseline[i+1:]:
            if other.left - cluster[-1].right > height:
                break
            cluster.append(other)
        if len(cluster) > 4 or any(b.left < a.right - 2 for a,b in zip(cluster, cluster[1:])):
            continue
        label = "".join(r.text for r in cluster)
        if re.fullmatch(pattern, group_key(label)) or (partial_count and valid_title(label, name)):
            matches.append(OcrLine(label, first.left, min(r.top for r in cluster),
                                   cluster[-1].right, max(r.bottom for r in cluster)))
    return matches[0] if len(matches) == 1 else None


def _header_anchor_box(lines: list[OcrLine], name: str) -> tuple[int, int, int, int] | None:
    """Bounding box of the OCR line(s) that prove the group header."""
    ordered = sorted(lines, key=lambda line: (line.top, line.left))
    single = [line for line in ordered if valid_title(line.text, name)]
    if single:
        line = single[0]
        return line.left, line.top, line.right, line.bottom
    for start in range(len(ordered)):
        for end in range(start + 1, min(len(ordered), start + 4) + 1):
            group = ordered[start:end]
            if header_is_group([line.text for line in group], name):
                return (
                    min(line.left for line in group), min(line.top for line in group),
                    max(line.right for line in group), max(line.bottom for line in group),
                )
    return None


def detect_message_bottom_ratio(
    image: Image.Image, client: tuple[int, int, int, int], fallback: float,
) -> float:
    """Find the full-width input-box top border below the message stream.

    A conversation screenshot has many short text edges, but the input box has
    a long horizontal hairline across almost the whole conversation pane. Using
    that visual boundary avoids hard-coded `bottom=0.865` clipping after DPI /
    window-size changes.
    """
    try:
        import numpy as np

        left, top, width, height = client
        x0 = left + int(width * 0.30)
        x1 = left + int(width * 0.92)
        y0 = top + int(height * 0.68)
        y1 = top + int(height * 0.94)
        if x1 <= x0 or y1 <= y0:
            return fallback
        gray = image.crop((x0, y0, x1, y1)).convert("L")
        pixels = np.asarray(gray, dtype=np.float32)
        if pixels.shape[0] < 3 or pixels.shape[1] < 10:
            return fallback
        row_delta = np.abs(np.diff(pixels, axis=0))
        mean_delta = row_delta.mean(axis=1)
        coverage = (row_delta > 6.0).mean(axis=1)
        eligible = (coverage >= 0.55) & (mean_delta >= 3.0)
        if not bool(eligible.any()):
            return fallback
        # Dense text and image edges can be much darker than the input
        # divider. Prefer a continuous, uniform rule reaching both sides.
        edge = max(1, pixels.shape[1] // 10)
        continuous = (eligible & (coverage >= .90)
                      & ((row_delta[:, :edge] > 6).mean(axis=1) >= .85)
                      & ((row_delta[:, -edge:] > 6).mean(axis=1) >= .85))
        if continuous.any():
            # A thin rule has a matching return to the background within
            # a few pixels. Reject the one-sided edge of a large rectangle.
            for index in np.flatnonzero(continuous):
                for offset in (1, 2, 3, 4):
                    j = index + offset
                    if (j < len(continuous) and continuous[j]
                            and (np.abs(pixels[index] - pixels[j+1]) < 5).mean() > .90):
                        return float(index + y0 - top) / height
            eligible = continuous
        score = np.where(eligible, mean_delta, -1.0)
        index = int(np.argmax(score))
        # `index` is the last row before the boundary delta; use it as bottom.
        return max(0.30, min(0.98, (index + y0 - top) / max(1, height)))
    except Exception:
        return fallback


def ensure_dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def find_main_window() -> int:
    """Return the largest visible/known top-level WeChat main window."""

    found: list[int] = []

    def visit(hwnd, _):
        try:
            title = win32gui.GetWindowText(hwnd).strip().casefold()
            if title not in WINDOW_TITLES:
                return
            # WeChat's embedded AppEx browser / mini-program uses
            # Chrome_WidgetWin_0 and is also titled 「微信」. On small screens
            # (main window < appex), choosing it makes Ctrl+F open a web page
            # instead of the chat search. The real chat window is Qt.
            if win32gui.GetClassName(hwnd).startswith("Chrome_WidgetWin_"):
                return
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if (right - left < 500 or bottom - top < 400) and win32gui.IsIconic(hwnd):
                # A minimized window can have a tiny off-screen rectangle.
                left, top, right, bottom = win32gui.GetWindowPlacement(hwnd)[4]
            if right - left >= 500 and bottom - top >= 400:
                found.append(hwnd)
        except Exception:
            return

    win32gui.EnumWindows(visit, None)
    if not found:
        return 0
    # Prefer a visible window, then the largest one.
    found.sort(
        key=lambda h: (
            win32gui.GetClassName(h).startswith("Qt"),
            bool(win32gui.IsWindowVisible(h)),
            (lambda r: (r[2] - r[0]) * (r[3] - r[1]))(win32gui.GetWindowRect(h)),
        ),
        reverse=True,
    )
    return int(found[0])


def has_search_popup(lines: list[OcrLine]) -> bool:
    """Keep exact headings. Require a nearby second UI label on a dropped glyph."""
    for title in lines:
        text = normalize(title.text)
        if text in ("搜索网络结果", "最近在搜"):
            return True
        if text not in ("搜索网络果", "搜索网结果", "搜索络结果", "搜网络结果", "索网络结果", "搜索网络结"):
            continue
        height = max(8, title.bottom - title.top)
        for sub in lines:
            if not (height * .6 <= sub.top - title.top <= height * 3.5
                    and abs(sub.left - title.left) <= height * 2):
                continue
            label = re.sub(r"[、,，·。]", "", normalize(sub.text))
            if label in ("文章公众号视频号等", "文童公众号视频号等"):
                return True
    return False


GROUP_SECTION_HEADINGS = ("群聊", "最常使用")


def _result_name_matches(text: str, name: str) -> bool:
    """Match a search result row; WeChat truncates long names with an ellipsis."""

    target = group_key(name)
    candidate = group_key(text)
    if target and target == candidate:
        return True
    candidate = re.sub(r"\(\d{1,5}(?:人)?\)$", "", candidate).rstrip()
    candidate = re.sub(r"^[\W_]+|[\W_]+$", "", candidate)
    if not candidate:
        return False
    if candidate == target:
        return True
    # Highlighted search rows on small screens sometimes pick up one or two
    # leading characters from the icon/search highlight (e.g. OCR reads
    # 「是 和 示 例 聊 吧」 or 「过 是 示 例 聊 吧」 for group 「示例聊吧」).
    # Accept the complete name inside a short noisy row; the following
    # header name+member-count check remains the hard guard.
    if len(target) >= 4 and target in candidate and len(candidate) <= len(target) + 4:
        return True
    if len(candidate) >= 6 and target.startswith(candidate):
        return True
    if len(candidate) >= 8 and SequenceMatcher(None, candidate, target, autojunk=False).ratio() >= 0.92:
        return True
    # Short group names have no prefix/fuzzy path above. A single Windows OCR
    # substitution (e.g. 人→入 in a four-character name) otherwise makes the
    # whole search fail. Only accept a same-length, same-first-character
    # one-character difference; the header title+member-count check after the
    # click remains the hard guard against opening the wrong chat.
    if len(target) >= 4 and len(candidate) == len(target) and candidate[0] == target[0]:
        if sum(a != b for a, b in zip(candidate, target)) == 1:
            return True
    return False


def group_search_hint(lines: list[OcrLine], name: str) -> str:
    """A privacy-light OCR diagnosis for the failed group lookup."""
    del name
    if any(
        any(heading in normalize(line.text) for heading in GROUP_SECTION_HEADINGS)
        and len(normalize(line.text)) <= 8
        for line in lines
    ):
        return "已识别群聊分区标题，但没有与群名相符的候选"
    return "未识别到「群聊 / 最常使用」分区标题"


def _search_end(label: str) -> bool:
    return ("搜索网络结果" in label or label in ("搜索网络果", "聊天记录")
            or label.startswith("聊天记录("))


def _same_baseline(a: OcrLine, b: OcrLine) -> bool:
    overlap = min(a.bottom, b.bottom) - max(a.top, b.top)
    return overlap * 2 >= max(2, min(a.bottom - a.top, b.bottom - b.top))


def _verified_label(text: str, name: str) -> bool:
    """Accept a full name or V08's long, visibly truncated prefix.

    Do not interpret a different class number, a plain substring or a
    one-character OCR substitution as proof of identity.
    """
    label, key = group_key(text), group_key(name)
    if not key:
        return False
    if label == key:
        return True
    prefix = label.rstrip(".")
    return (label.endswith("...") and 12 <= len(prefix) < len(key)
            and key.startswith(prefix))


class _AmbiguousLabel(VisualError):
    def __init__(self, row):
        super().__init__("候选群名的前后缀或编号有歧义，请手动打开目标群后选择「读取当前群」",
                         "visual_group_not_found", search_reason="ambiguous_suffix")
        self.bounds = row.left, row.top, row.right, row.bottom
        self.retry_query = False


def _dot_variant(label: str, target: str) -> bool:
    """Only compare OCR evidence to a separately verified ellipsized row."""
    if not target.endswith("..."):
        return False
    prefix = target[:-3]
    return label.startswith(prefix) and bool(re.fullmatch(r"""[.。·、,"']{1,4}""", label[len(prefix):]))


def _year_fragment(row, label, target, x, right, h, tol):
    """A second pass can split a year range into overlapping sub-boxes.

    Only accept a fragment within the corresponding part of an already
    verified row. A different year, or a digit beyond the row, stays a veto.
    """
    if row.left < x-tol or row.right > right+tol:
        return False
    if abs(row.left-x) <= tol:
        return label in (target[:4], target[:8], target[:9]) and row.right <= right-h
    if not 1.5*h <= row.left-x <= 4*h:
        return False
    return ((label == target[5:9] and row.right <= right-h)
            or (label == target[5:] and abs(row.right-right) <= tol))


def group_result_from_ocr(lines: list[OcrLine], name: str, *, require_unique=False) -> OcrLine | None:
    """V08 search sections with strict boundaries for automatic clicks.

    Prefer the explicit group section when WeChat repeats the same result.
    A candidate still needs a fresh frame and the opened group's title.
    """
    target = group_key(name)
    if not target:
        return None
    labels = [(line, normalize(line.text)) for line in lines if line.bottom > line.top]
    headings = [line for line, label in labels
                if label in GROUP_SECTION_HEADINGS or (not require_unique and len(label) <= 8
                    and any(h in label for h in GROUP_SECTION_HEADINGS))]
    if not headings:
        return None
    # Nothing below history / web search is a local group result. Contact
    # sections, however, can be followed by a real group section.
    terminal = min((r.top for r, label in labels if _search_end(label)), default=float("inf"))
    separators = [r.top for r, label in labels
                  if label in ("联系人", "公众号", "小程序") or label.startswith("联系人(")]
    separators.extend(s.top for s in headings)
    sizes = sorted(r.bottom - r.top for r, _ in labels)
    typical = sizes[len(sizes) // 2]
    matches = []
    frequent = []
    for section in headings:
        h = section.bottom - section.top
        limit = min(terminal, section.bottom + max(h * 4, typical * 6),
                    min((y for y in separators if y >= section.bottom), default=terminal))
        for row, _ in labels:
            if not section.bottom <= row.top < limit:
                continue
            if require_unique:
                if not section.left - h <= row.left <= section.left + 8 * max(h, 8):
                    continue
                if _verified_label(row.text, name):
                    if normalize(section.text) == "群聊":
                        matches.append(row)
                    else:
                        frequent.append(row)
            elif _result_name_matches(row.text, name):
                matches.append(row)
    if not matches:
        matches = frequent
    if not matches:
        return None
    first = min(matches, key=lambda row: (row.top, row.left))
    if not require_unique:
        return first
    for row in matches:
        if not _same_baseline(first, row) or min(first.right, row.right) <= max(first.left, row.left):
            raise VisualError("搜索结果存在多个匹配群，已停止选择", "visual_group_not_found",
                              search_reason="multiple_rows")
    # Windows can put an extra digit in its own box, or one OCR pass may
    # see a suffix the other pass omitted. A substring isn't a unique name.
    for row, label in labels:
        if not label or not _same_baseline(row, first) or _verified_label(row.text, name):
            continue
        gap = max(row.left - first.right, first.left - row.right)
        digits = re.findall(r"\d+", label)
        if (-2 <= gap <= max(3, (first.bottom - first.top) // 2)
                or (gap < 0 and (target in group_key(row.text)
                                 or (digits and digits != re.findall(r"\d+", target))))):
            raise _AmbiguousLabel(first)
    return first


def header_is_group(texts: list[str], name: str) -> bool:
    """Recognize the group header even if OCR splits name and count lines."""

    if any(valid_title(text, name) for text in texts):
        return True
    joined = "".join(texts)
    if valid_title(joined, name):
        return True
    # Do not accept a suffix of another group's longer name.
    return False



class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("ki", _KeyboardInput), ("mi", _MouseInput), ("hi", _HardwareInput)]


class _Input(ctypes.Structure):
    _anonymous_ = ("value",)
    _fields_ = [("type", wintypes.DWORD), ("value", _InputUnion)]


def _unicode_units(text: str):
    raw = text.encode("utf-16-le")
    for i in range(0, len(raw), 2):
        yield int.from_bytes(raw[i : i + 2], "little")


def send_unicode(text: str) -> None:
    inputs = []
    for unit in _unicode_units(text):
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            item = _Input()
            item.type = 1  # INPUT_KEYBOARD
            item.ki = _KeyboardInput(0, unit, flags, 0, 0)
            inputs.append(item)
    if not inputs:
        return
    array = (_Input * len(inputs))(*inputs)
    sent = ctypes.windll.user32.SendInput(len(inputs), array, ctypes.sizeof(_Input))
    if sent != len(inputs):
        raise VisualError("系统没有接受模拟文字输入，微信搜索未执行", "visual_input_blocked")


def _wait_for_ocr_engine():
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    engine = OcrEngine.try_create_from_language(Language("zh-Hans"))
    if engine is None:
        engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise VisualError("Windows 中文 OCR 不可用，请在系统设置中安装中文语言包", "visual_ocr_unavailable")
    return engine


def _ocr_box(rects, size, angle):
    """Map WinRT's deskewed word boxes back onto the original screenshot."""
    if not angle:
        return (int(min(r.x for r in rects)), int(min(r.y for r in rects)),
                int(max(r.x + r.width for r in rects)), int(max(r.y + r.height for r in rects)))
    cx, cy = size[0] / 2, size[1] / 2
    theta = math.radians(angle)
    cos, sin = math.cos(theta), math.sin(theta)
    # Rotate each word around the bitmap centre *before* reducing to one
    # bounding box. Even 2 degrees can displace a sidebar row by 20 pixels.
    points = [(cx + x * cos - y * sin, cy + x * sin + y * cos)
              for r in rects for x in (r.x-cx, r.x+r.width-cx)
              for y in (r.y-cy, r.y+r.height-cy)]
    xs, ys = zip(*points)
    return (max(0, math.floor(min(xs))), max(0, math.floor(min(ys))),
            min(size[0], math.ceil(max(xs))), min(size[1], math.ceil(max(ys))))


async def _ocr_async(image: Image.Image) -> list[OcrLine]:
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(buffer.getvalue())
    await writer.store_async()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    engine = _wait_for_ocr_engine()
    result = await engine.recognize_async(bitmap)
    lines: list[OcrLine] = []
    for line in result.lines:
        words = list(line.words)
        if not words:
            continue
        rects = [word.bounding_rect for word in words]
        x, y, right, bottom = _ocr_box(rects, image.size, result.text_angle)
        if x < right and y < bottom:
            lines.append(OcrLine(line.text, x, y, right, bottom))
    lines.sort(key=lambda line: (line.top, line.left))
    return lines


def ocr_image(image: Image.Image) -> list[OcrLine]:
    try:
        return asyncio.run(asyncio.wait_for(_ocr_async(image), timeout=15))
    except asyncio.TimeoutError as exc:
        raise VisualError("微信文字识别超时", "visual_timeout") from exc


class WeChatScreen:
    """Concrete screen for notice_app.visual.read_group."""

    def __init__(self, *, stop_event: threading.Event | None = None, ready_timeout: float = 10.0):
        ensure_dpi_aware()
        self._stop = stop_event or threading.Event()
        self.current_only = False
        self._session_title: str | None = None
        self._ready_timeout = ready_timeout
        self._notice = ReadingNotice()
        self._main = 0
        self._query_hwnd: int | None = None
        self._search_active = False
        self._previous_foreground = 0
        self._saved_cursor: tuple[int, int] | None = None
        self._focus_taken = False
        self._prepared = False
        self._preferred_height = 0
        self._input_tick: int | None = None
        self._input_pos = None
        self._aborted = False
        self._stage = "启动"
        self._last_header_lines: list[str] = []
        self._last_header_image: Image.Image | None = None
        self._last_page_image: Image.Image | None = None
        self._previous_page_image: Image.Image | None = None
        self._last_search_image: Image.Image | None = None
        self._last_search_hint = ""
        self._last_search_lines: list[str] = []
        self._layout = ChatLayout()
        self._header_probe = None
        self._header_probes = []
        self._layout_checked = False
        self._last_header_ocr_lines: list[OcrLine] = []

    # ── small checks ───────────────────────────────────────────────────────

    def cancel(self) -> None:
        self._stop.set()

    def _check_stop(self) -> None:
        tick=time.monotonic()
        if tick>self.cycle_deadline or tick-getattr(self,"_last_check",tick)>90:
            self._aborted=True
            raise Interrupted("读取超时或系统休眠，已停止操作微信", cause="超时或休眠")
        self._last_check=tick
        if self._stop.is_set():
            raise Interrupted("已按要求停止微信读取", cause="主动停止")

    def _sleep(self, seconds: float) -> None:
        if self._stop.wait(max(0.0, seconds)):
            raise Interrupted("已按要求停止微信读取", cause="主动停止")

    @staticmethod
    def _move_at(pos, tick, *, previous_tick=None, origin=None):
        # Require a Windows cursor history entry for the actual last input.
        # A wheel, click or keystroke alone must never qualify as pointer drift.
        class Point(ctypes.Structure):
            _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]
        point = Point(pos[0] & 65535, pos[1] & 65535, tick, 0)
        history = (Point * (1 if previous_tick is None else 64))()
        count = ctypes.windll.user32.GetMouseMovePointsEx(
            ctypes.sizeof(Point), ctypes.byref(point), history, len(history), 1)
        if count < 1 or history[0].time != tick:
            return False
        if previous_tick is None:
            return True
        # The cursor moved between reading the clock and the coordinates.
        # Require evidence for BOTH samples; a key followed by a move is not drift.
        for entry in history[:count]:
            dx = ctypes.c_short(entry.x - origin[0]).value
            dy = ctypes.c_short(entry.y - origin[1]).value
            if dx*dx + dy*dy > 96**2:
                return False
            if entry.time == previous_tick:
                return True
        return False

    @staticmethod
    def _mouse_button():
        # Sample mouse buttons only. No keyboard logging, hooks or background polling.
        return any(win32api.GetAsyncKeyState(vk) & 0x8001 for vk in (1, 2, 4, 5, 6))

    def _remember_input(self):
        self._mouse_button()
        self._input_pos = win32gui.GetCursorPos()
        self._input_tick = self._last_input_tick()

    def _check_input(self):
        if self._input_tick is None:
            return
        tick = self._last_input_tick()
        if tick == self._input_tick and tick >= 0:
            return
        start = time.monotonic()
        cause = "输入来源未确认"
        unconfirmed = None
        while tick >= 0 and self._input_pos is not None:
            if self._mouse_button():
                cause = "鼠标按键"
                break
            if win32gui.GetForegroundWindow() != self._main:
                cause = "窗口切换"
                break
            pos = win32gui.GetCursorPos()
            dx, dy = (a-b for a,b in zip(pos, self._input_pos))
            if dx*dx + dy*dy > 96**2:
                cause = "大幅移动鼠标"
                break
            if unconfirmed is not None and unconfirmed != tick:
                moved = self._move_at(pos, tick, previous_tick=unconfirmed, origin=self._input_pos)
            else:
                moved = self._move_at(pos, tick)
            if not moved:
                if unconfirmed is None:
                    # One bounded retry for a racing cursor sample or late
                    # motion history. Never adopt a new baseline on a timer.
                    unconfirmed = tick
                    self._sleep(.02)
                    self._check_stop()
                    tick = self._last_input_tick()
                    continue
                cause = "非移动输入或无法验证"
                break
            unconfirmed = None
            if time.monotonic() - start > 1.2:
                cause = "持续移动鼠标"
                break
            # Wait for a quiet pointer before any further click or key input.
            self._sleep(0.24)
            self._check_stop()
            latest = self._last_input_tick()
            if latest == tick:
                if self._mouse_button() or win32gui.GetForegroundWindow() != self._main:
                    break
                self._input_tick = tick
                return
            tick = latest
        self._aborted = True
        raise Interrupted(f"{cause}，微信读取已停止（阶段：{self._stage}）", cause=cause)

    @staticmethod
    def _window_exe(hwnd):
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        handle = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if ctypes.windll.kernel32.QueryFullProcessImageNameW(
                    wintypes.HANDLE(int(handle)), 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).casefold()
            return ""
        finally:
            handle.Close()

    def _hidden_appex(self, hwnd):
        try:
            return bool(hwnd and win32gui.IsWindow(hwnd)
                        and not win32gui.IsWindowVisible(hwnd)
                        and win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_0"
                        and win32gui.GetWindowText(hwnd) == ""
                        and self._window_exe(hwnd) == "wechatappex.exe")
        except Exception:
            return False

    def _settle_result_click(self):
        """Only after clicking a verified result. Never read or send input to AppEx."""
        self._check_stop()
        fg = win32gui.GetForegroundWindow()
        if fg == self._main or not self._hidden_appex(fg):
            self._check_foreground()
            return
        tick = self._input_tick
        self._result_focus = "waiting"
        for step in range(31):
            self._check_stop()
            if (tick is None or tick < 0 or self._last_input_tick() != tick
                    or self._mouse_button() or win32gui.GetCursorPos() != self._input_pos):
                self._aborted = True
                self._result_focus = "input_changed"
                raise Interrupted("切换群聊时检测到用户输入，已停止", cause="用户输入")
            current = win32gui.GetForegroundWindow()
            if current == self._main:
                self._check_foreground()
                self._result_focus = "returned" if step <= 20 else "settled"
                return
            if current != fg or win32gui.IsWindowVisible(fg):
                break
            if step == 20:
                # One ordinary foreground request only. No synthetic click,
                # keyboard shortcut or foreground queue attachment.
                try:
                    if (not self._hidden_appex(fg) or not win32gui.IsWindowVisible(self._main)
                            or win32gui.IsIconic(self._main)
                            or self._window_exe(self._main) not in ("weixin.exe", "wechat.exe")
                            or win32gui.GetAncestor(win32gui.WindowFromPoint(self._input_pos), 2) != self._main
                            or win32gui.GetForegroundWindow() != fg or self._last_input_tick() != tick):
                        break
                    self._check_stop()
                    self._result_focus = "requested"
                    win32gui.SetForegroundWindow(self._main)
                except Interrupted:
                    raise
                except Exception:
                    self._result_focus = "request_failed"
            self._sleep(.10)
        self._aborted = True
        raise Interrupted("群聊切换后微信主窗口未恢复，已停止读取", cause="窗口切换")

    def _owned_search(self, hwnd, *, result=False):
        if not hwnd or not (result or getattr(self, "_search_active", False)):
            return False
        try:
            if not (win32gui.IsWindowVisible(hwnd)
                    and win32gui.GetWindow(hwnd,4) == self._main
                    and re.fullmatch(r"Qt\d+QWindowToolSaveBits",win32gui.GetClassName(hwnd))
                    and win32process.GetWindowThreadProcessId(hwnd) ==
                        win32process.GetWindowThreadProcessId(self._main)):
                return False
            x,y,width,height = self._client_geometry()
            l,t,r,b = win32gui.GetWindowRect(hwnd)
            return (x<=l<x+width*.24 and y<=t<y+height*.23 and
                    200<=r-l<=width*.85 and b-t>=80 and r<=x+width)
        except Exception:
            return False

    def _focus_allowed(self):
        fg = win32gui.GetForegroundWindow()
        if fg == self._main:
            return not getattr(self, "_query_hwnd", None)
        return (self._owned_search(fg)
                and getattr(self, "_query_hwnd", None) in (None,fg))

    def _check_foreground(self) -> None:
        self._check_stop()
        self._check_input()
        if not self._main or not win32gui.IsWindow(self._main):
            self._aborted = True
            raise Interrupted("微信主窗口已关闭，微信读取已停止", cause="窗口关闭")
        if self._focus_allowed():
            return
        # A UI transition (e.g. closing our own search result) can leave the
        # foreground handle different for a moment. Allow a short settle
        # window before declaring that a user switch interrupted the read.
        deadline = time.monotonic() + 0.9
        while time.monotonic() < deadline:
            self._sleep(0.08)
            self._check_input()
            if self._focus_allowed():
                return
        self._aborted = True
        raise Interrupted(f"窗口切换，微信读取已停止（阶段：{self._stage}）", cause="窗口切换")

    def _covering_windows(self, rect):
        """Detect visible top-level windows above WeChat without reading titles."""
        l,t,r,b = rect
        covers = []
        notice = getattr(self._notice, "_hwnd", None)
        passed_main = False
        def visit(hwnd, _):
            nonlocal passed_main
            if hwnd == self._main:
                passed_main = True
            if passed_main or hwnd == notice or not win32gui.IsWindowVisible(hwnd):
                return
            try:
                a,c,d,e = bounds = win32gui.GetWindowRect(hwnd)
                x0,y0,x1,y1 = max(a,l),max(c,t),min(d,r),min(e,b)
                if x1 <= x0 or y1 <= y0:
                    return
                # Ignore cloaked windows, invisible frame margins and desktop
                # shells whose bounds intersect but do not cover the client.
                point = ((x0+x1)//2, (y0+y1)//2)
                if win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2) == hwnd:
                    covers.append(bounds)
            except win32gui.error:
                pass  # A transient window closed during enumeration.
        win32gui.EnumWindows(visit, None)
        if not passed_main:
            raise Interrupted("无法核实微信窗口位置，读取已停止", cause="窗口切换")
        return covers

    def _avoid_overlays(self):
        if not self._prepared:
            return
        self._check_foreground()
        x,y,width,height = self._client_geometry()
        rect = (x,y,x+width,y+height)
        covers = self._covering_windows(rect)
        if not covers:
            return
        target = _unobstructed_rect(rect, covers)
        if not target:
            raise Interrupted("微信被其他窗口遮挡，请移开浮窗后重试", cause="窗口遮挡")
        self._check_foreground()
        hwnd = self._main
        placement = win32gui.GetWindowPlacement(hwnd)
        if ctypes.windll.user32.IsZoomed(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            self._sleep(.25)
            self._check_foreground()
        l,t,r,b = target
        # Keep the title and the input divider in the calibrated range.
        # A full-height sliver beside a floating window is not a stable
        # replacement for a maximized client.
        w,h = min(r-l, TARGET_CLIENT_SIZE[0]), min(b-t, TARGET_CLIENT_SIZE[1])
        l,t = l+(r-l-w)//2, t+(b-t-h)//2
        r,b = l+w,t+h
        a,c,d,e = win32gui.GetWindowRect(hwnd)
        cx,cy,cw,ch = self._client_geometry()
        win32gui.SetWindowPos(hwnd, 0, l-(cx-a), t-(cy-c), r-l+d-a-cw, b-t+e-c-ch,
                              win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER)
        previous = getattr(self, "_overlay_restore", None)
        self._overlay_restore = (previous[0] if previous else placement, win32gui.GetWindowRect(hwnd))
        self._sleep(.45)
        self._check_foreground()
        x,y,width,height = self._client_geometry()
        if self._covering_windows((x,y,x+width,y+height)):
            raise Interrupted("微信仍被浮窗遮挡，请移开后重试", cause="窗口遮挡")

    def _screen(self) -> Image.Image:
        self._check_foreground()
        image = self._notice.grab(ImageGrab.grab)
        self._check_foreground()
        return image.convert("RGB")

    def _client_geometry(self) -> tuple[int, int, int, int]:
        left, top = win32gui.ClientToScreen(self._main, (0, 0))
        client = win32gui.GetClientRect(self._main)
        return int(left), int(top), int(client[2]), int(client[3])

    def _box(self, left_ratio, top_ratio, right_ratio, bottom_ratio) -> tuple[int, int, int, int]:
        left, top, width, height = self._client_geometry()
        return (
            int(left + width * left_ratio),
            int(top + height * top_ratio),
            int(left + width * right_ratio),
            int(top + height * bottom_ratio),
        )

    def _ocr_region(self, image: Image.Image, box, *, scale: float = 1.0) -> list[OcrLine]:
        x0, y0, x1, y1 = box
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(image.width, x1), min(image.height, y1)
        if x1 <= x0 or y1 <= y0:
            return []
        crop = image.crop((x0, y0, x1, y1))
        if scale != 1.0:
            crop = crop.resize(
                (max(1, int(crop.width * scale)), max(1, int(crop.height * scale))),
                Image.Resampling.LANCZOS,
            )
        lines = ocr_image(crop)
        if scale != 1.0:
            return [
                OcrLine(
                    l.text,
                    x0 + int(l.left / scale),
                    y0 + int(l.top / scale),
                    x0 + int(l.right / scale),
                    y0 + int(l.bottom / scale),
                )
                for l in lines
            ]
        return [
            OcrLine(l.text, x0 + l.left, y0 + l.top, x0 + l.right, y0 + l.bottom)
            for l in lines
        ]

    # ── window preparation / focus ─────────────────────────────────────────

    def _find_waiting_main(self) -> int:
        deadline = time.monotonic() + self._ready_timeout
        while True:
            self._check_stop()
            hwnd = find_main_window()
            if hwnd:
                return hwnd
            if time.monotonic() >= deadline:
                raise VisualError(
                    "没有找到已登录的微信主窗口。请先登录微信桌面版，再点「立即同步」。",
                    "visual_unavailable",
                )
            self._sleep(0.25)

    def _last_input_tick(self) -> int:
        class LastInputInfo(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = LastInputInfo()
        info.cbSize = ctypes.sizeof(info)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return -1
        return int(info.dwTime)

    def _user_idle_seconds(self) -> float:
        tick = self._last_input_tick()
        if tick < 0:
            return 999.0
        return ((ctypes.windll.kernel32.GetTickCount() - tick) & 0xffffffff) / 1000.0

    def _note_own_input(self) -> None:
        # Sample our own input promptly, then keep the rest of the settle
        # interval interruptible instead of absorbing all user input for 300 ms.
        self._sleep(0.05)
        self._remember_input()
        self._sleep(0.25)
        self._check_stop()
        self._check_input()

    def _wait_for_user_quiet(self, seconds: float = 0.25, timeout: float = 4.0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            self._check_stop()
            if self._user_idle_seconds() >= seconds:
                return
            if time.monotonic() >= deadline:
                raise Interrupted("键鼠仍在操作，未开始读取微信。请点同步后松开键鼠，等待提示消失。",
                                  cause="启动时键鼠未静止")
            self._sleep(0.15)

    def _show_main(self) -> None:
        # SW_SHOW on a tray-hidden Qt window can expose a stale surface
        # without reactivating WeChat. Only restore a taskbar minimization.
        if not win32gui.IsWindowVisible(self._main):
            raise VisualError(
                "微信已隐藏，请双击系统托盘的微信图标打开主窗口，再点「立即同步」。平时可将微信最小化到任务栏。",
                "visual_unavailable",
            )
        if win32gui.IsIconic(self._main):
            win32gui.ShowWindow(self._main, win32con.SW_RESTORE)
            self._sleep(0.30)

    def _ensure_main_geometry(self) -> None:
        """Put the main window at the exact size the OCR geometry was tuned for.

        The initial real validation (and all 12/12 runs) used a WeChat client
        of 2561×1529.  After a reboot or a display-resolution change WeChat
        can restore as a maximized 3840×2088 window, or as a normal-size
        window at stale off-screen coordinates.  Both change the line
        layout / clip the screenshot.  Normalize to the validated client
        rectangle, fully on the primary screen, before taking pages.
        """

        try:
            if ctypes.windll.user32.IsZoomed(self._main):
                win32gui.ShowWindow(self._main, win32con.SW_RESTORE)
                self._sleep(0.30)
            rect = win32gui.GetWindowRect(self._main)
            client = win32gui.GetClientRect(self._main)
            cw, ch = client[2], client[3]
            work = _work_area_for(self._main)
            work_left, work_top, work_right, work_bottom = work
            fits = (
                rect[0] >= work_left and rect[1] >= work_top
                and rect[2] <= work_right and rect[3] <= work_bottom
            )
            # 2561×1529 is the original calibration size, only a cap now:
            # common 1920×1080 / 1366×768 / scaled displays must stay on-screen.
            if (cw, ch) == TARGET_CLIENT_SIZE and fits:
                return
            outer_w, outer_h = rect[2] - rect[0], rect[3] - rect[1]
            x, y, target_w, target_h = fit_client_to_work_area(cw, ch, outer_w, outer_h, work)
            extra_w, extra_h = outer_w - cw, outer_h - ch
            win32gui.SetWindowPos(
                self._main,
                0,
                x,
                y,
                target_w + extra_w,
                target_h + extra_h,
                win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE,
            )
            self._sleep(0.30)
        except Exception:
            # Do not abort a read only because resizing was unavailable; the
            # subsequent foreground/header checks still validate the screen.
            pass

    def _set_foreground(self, hwnd: int) -> bool:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        # Standard desktop fallback: temporarily share the foreground queue.
        try:
            fg = win32gui.GetForegroundWindow()
            fg_tid, _ = win32process.GetWindowThreadProcessId(fg)
            cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            if fg_tid:
                win32process.AttachThreadInput(cur_tid, fg_tid, True)
            try:
                win32gui.BringWindowToTop(hwnd)
                win32gui.SetForegroundWindow(hwnd)
            finally:
                if fg_tid:
                    win32process.AttachThreadInput(cur_tid, fg_tid, False)
        except Exception:
            pass
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if win32gui.GetForegroundWindow() == hwnd:
                return True
            self._sleep(0.1)
        return win32gui.GetForegroundWindow() == hwnd

    def set_reading_progress(self, theme, number, total, retry):
        self._notice.update(theme, number, total, retry)

    def _prepare(self) -> None:
        if self._prepared:
            return
        self._notice.waiting()
        self._main = self._find_waiting_main()
        self._previous_foreground = win32gui.GetForegroundWindow()
        self._saved_cursor = win32gui.GetCursorPos()
        self._notice.show(self._main, _work_area_for(self._main))
        self._wait_for_user_quiet()
        self._show_main()
        self._ensure_main_geometry()
        if not self._set_foreground(self._main):
            raise VisualError(
                "无法把微信窗口切到前台。请确认微信已登录且桌面未锁定，然后重试。",
                "visual_unavailable",
            )
        self._aborted = False
        self._remember_input()
        self._prepared = True
        self._focus_taken = True
        self._check_foreground()

    # ── keyboard / mouse ────────────────────────────────────────────────────

    def _tap(self, vk: int) -> None:
        self._check_foreground()
        win32api.keybd_event(vk, 0, 0, 0)
        win32api.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        self._note_own_input()

    def _ctrl_combo(self, vk: int) -> None:
        self._check_foreground()
        win32api.keybd_event(VK_CONTROL, 0, 0, 0)
        try:
            win32api.keybd_event(vk, 0, 0, 0)
            win32api.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        finally:
            win32api.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        self._note_own_input()

    def _type_text(self, text: str) -> None:
        self._check_foreground()
        send_unicode(text)
        self._note_own_input()

    def _click(self, x: int, y: int) -> None:
        self._check_foreground()
        try:
            win32api.SetCursorPos((x, y))
            got = win32gui.GetCursorPos()
        except Exception as exc:
            raise VisualError(
                "当前进程无法控制鼠标或窗口（可能权限不足/桌面被锁定），微信读取已停止",
                "visual_input_blocked",
            ) from exc
        if abs(got[0] - x) > 2 or abs(got[1] - y) > 2:
            raise VisualError(
                "当前进程无法控制鼠标或窗口（可能权限不足/桌面被锁定），微信读取已停止",
                "visual_input_blocked",
            )
        win32api.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        self._note_own_input()

    def _click_line(self, line: OcrLine) -> None:
        self._click(*line.center)

    def _scroll(self, notches: int) -> None:
        self._check_foreground()
        left, top, width, height = self._client_geometry()
        # The message pane is the right-hand side and vertically central.
        layout = self._layout
        x = left + int(width * (layout.content_left + layout.content_right) / 2)
        y = top + int(height * (layout.content_top + layout.content_bottom) / 2)
        try:
            win32api.SetCursorPos((x, y))
            step = 120 if notches > 0 else -120
            for _ in range(abs(notches)):
                win32api.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, step, 0)
        except Exception as exc:
            raise VisualError(
                "当前进程无法控制鼠标或窗口（可能权限不足/桌面被锁定），微信读取已停止",
                "visual_input_blocked",
            ) from exc
        self._note_own_input()
        # Give WeChat's scroll/settle time to finish. The real 示例 20-notch
        # probe had a clean 7-line overlap after this settle; 0.30 s could
        # capture a mid-scroll frame and produce a false page gap.
        self._sleep(0.80)

    # ── OCR regions ────────────────────────────────────────────────────────

    def _search_lines(self, image: Image.Image) -> list[OcrLine]:
        box = self._box(SEARCH_LEFT, SEARCH_TOP, SEARCH_RIGHT, SEARCH_BOTTOM)
        return self._ocr_region(
            image,
            box,
            scale=self._ocr_scale_for_box(box),
        )

    def _ocr_scale_for_box(self, box: tuple[int, int, int, int], target_width: int = 2300) -> float:
        """Normalize OCR text size instead of assuming one monitor/window size."""
        width = max(1, box[2] - box[0])
        return max(1.25, min(2.75, target_width / width))

    def _search_lines_enhanced(self, image: Image.Image) -> list[OcrLine]:
        """Grayscale/autocontrast fallback for colored, very short names.

        Real case: the blue-highlighted two-character group name 「创飞」 was
        completely skipped by Windows OCR on the color screenshot.  A
        grayscale autocontrast pass at 2x read it as "`创飞" (leading OCR
        mark is stripped by the matcher).
        """

        gray = ImageOps.autocontrast(ImageOps.grayscale(image))
        box = self._box(SEARCH_LEFT, SEARCH_TOP, SEARCH_RIGHT, SEARCH_BOTTOM)
        return self._ocr_region(
            gray,
            box,
            scale=self._ocr_scale_for_box(box),
        )

    def _header_ok(self, image: Image.Image, name: str) -> bool:
        lay = self._layout
        lines = self._ocr_region(
            image,
            self._box(lay.header_left, lay.header_top, lay.header_right, lay.header_bottom),
            scale=2.0,
        )
        self._last_header_lines = [line.text for line in lines]
        self._last_header_ocr_lines = lines
        return header_is_group(self._last_header_lines, name)

    def _header_ok_enhanced(self, image: Image.Image, name: str) -> bool:
        lay = self._layout
        gray = ImageOps.autocontrast(ImageOps.grayscale(image))
        lines = self._ocr_region(
            gray,
            self._box(lay.header_left, lay.header_top, lay.header_right, lay.header_bottom),
            scale=2.0,
        )
        texts = [line.text for line in lines]
        self._last_header_ocr_lines = lines
        if header_is_group(texts, name):
            self._last_header_lines = texts
            return True
        if not self._last_header_lines:
            self._last_header_lines = texts
        return False

    def _probe_title(self, image, name, geometry, box, scale):
        if getattr(self, "_prepared", False):
            self._check_foreground()
        x, y, right, bottom = box
        lines = self._ocr_region(image, box, scale=scale)
        pattern = re.escape(group_key(name)) + r"\([1-9][0-9]{0,4}\)"
        ordered = sorted(lines, key=lambda l: l.left)
        ok = False
        if 1 <= len(ordered) <= 4:
            a = ordered[0]
            h = a.bottom - a.top
            # Only join adjacent fragments on one baseline. Don't accept
            # a suffix cut off at the edge, or concatenate separate rows.
            ok = (h >= 6 and a.left >= x + 3 and
                  all(y < l.top < l.bottom < bottom and l.right < right - 2
                      and abs(l.top+l.bottom-a.top-a.bottom) <= h
                      for l in ordered) and
                  all(-2 <= b.left-p.right <= h for p,b in zip(ordered, ordered[1:]))
                  and bool(re.fullmatch(pattern, group_key("".join(l.text for l in ordered)))))
        log = getattr(self, "_header_probes", [])
        self._header_probes = (log + [(box, scale, len(lines), ok)])[-32:]
        if not ok:
            return False
        self._last_header_lines = ["".join(l.text for l in ordered)]
        self._last_header_ocr_lines = [OcrLine(self._last_header_lines[0], a.left,
            min(l.top for l in ordered), max(l.right for l in ordered), max(l.bottom for l in ordered))]
        self._header_probe = (name, geometry, box, scale)
        return True

    def _locate_title(self, image, name, geometry, band, dpi, lines):
        left, top, width, height = geometry
        unit = dpi / 96
        center = top + 55 * unit
        seeds = [l for l in lines if left + width*.08 <= l.left <= left + width*.65
                 and 6 <= l.bottom-l.top <= 36*unit and l.right-l.left >= 10*unit
                 and abs((l.top+l.bottom)/2-center) <= 30*unit]
        seeds.sort(key=lambda l: abs((l.top+l.bottom)/2-center))
        boxes = []
        for l in seeds[:2]:
            h = l.bottom-l.top
            boxes.append((max(left, l.left-2*h), max(top, l.top-h),
                          min(left+width, max(l.right+3*h, l.left+(len(group_key(name))+6)*h)),
                          min(top+band, l.bottom+h)))
        # No usable line or an incomplete seed: cover narrow sidebars too.
        x = left + int(width*.08)
        boxes.append((x, max(top, round(center-26*unit)), min(left+width-5,x+1300),
                      min(top+band,round(center+30*unit))))
        from .line_ocr import recognize
        for l in seeds[:2]:
            pad = max(4,round((l.bottom-l.top)*.5))
            roi = (max(left,l.left-pad),max(top,l.top-pad),
                   min(left+width,l.right+pad),min(top+band,l.bottom+pad))
            if getattr(self, "_prepared", False):
                self._check_foreground()
            txt,score = recognize(image,roi)
            if score>=.93 and re.fullmatch(re.escape(group_key(name))+r"\([1-9][0-9]{0,4}\)",group_key(txt)):
                self._last_header_lines = [txt]
                self._last_header_ocr_lines = [OcrLine(txt,l.left,l.top,l.right,l.bottom)]
                return True
        # Normalize glyph height instead of scaling the whole client.
        for l in seeds[:2]:
            h = l.bottom-l.top
            for margin, pixels in ((1,42),(.7,24),(.43,24),(2.3,32)):
                pad = round(margin*h)
                box = (max(left,l.left-pad),max(top,l.top-pad),
                       min(left+width,l.right+pad),min(top+band,l.bottom+pad))
                scale = max(1.0,min(4.0,round(4*pixels/h)/4))
                if (box[2]-box[0])*scale <= 4000 and self._probe_title(image,name,geometry,box,scale):
                    return True
        for box in dict.fromkeys(boxes):
            for scale in (2.0, 2.75, 3.5, 1.5):
                if (box[2]-box[0])*scale <= 4000 and self._probe_title(image,name,geometry,box,scale):
                    return True
        # v0.6: generated boxes above can miss the title on the 96 DPI screenshot.
        # Try small uniform pads around each seed line at scales that read the
        # actual v4 header offline (padding 14/22 px; 3.0/3.5/4.0). Keep the
        # existing boxes/order untouched.
        padded = []
        for l in seeds[:2]:
            for pad in (14, 22, 8):
                cand = (max(left, l.left-pad), max(top, l.top-pad),
                        min(left+width, l.right+pad), min(top+band, l.bottom+pad))
                if cand not in boxes and cand not in padded:
                    padded.append(cand)
        for box in padded:
            for scale in (3.0, 3.5, 4.0, 2.75, 2.0, 1.5, 2.5):
                if (box[2]-box[0])*scale <= 4000 and self._probe_title(image,name,geometry,box,scale):
                    return True
        return False

    def _header_ok_wide(self, image: Image.Image, name: str) -> bool:
        """Fallback using the whole top strip.

        Real failure: with the very short title 「创飞(4)」 Windows OCR returned
        no text at all from the tight header crop (even at 2x grayscale),
        while the same screenshot's full top strip recognized
        「创 飞 （ 4 ）」. The wider crop is harmless because header_is_group
        still requires the exact whitelist name plus a member count.
        """

        # The header is fixed-height UI, not proportional: at 1280×720 the
        # title sits at y≈73–94 (10–13% of the window), outside the old
        # 0–12% strip; the old 1.0× OCR of that strip returned zero lines.
        # Use a taller top strip and the same text-size normalization as the
        # search crop; header_is_group still requires the exact name+count.
        # Window controls scale with the system DPI, not client height.
        left, top, width, height = self._client_geometry()
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(self._main) or 96
        except (AttributeError, TypeError, ctypes.ArgumentError):
            dpi = 96
        # Limit fallback to the title band. Never scan a tall pane's messages.
        band = min(height // 4, max(112, round(74 * dpi / 96)))
        box = (left + int(width * (.06 if getattr(self,"_narrow_sidebar",False) else .12)), top, left + width, top + band)
        lines = self._ocr_region(image, box, scale=self._ocr_scale_for_box(box))
        for scale in (None, 1.0, 1.5):
            if scale is not None:
                tight = (left + round(width * .18), top + round(band * .38),
                         left + width - 5, top + band)
                lines = self._ocr_region(image, tight, scale=scale)
            # Do not mistake the chat list at the left for the open chat.
            lines = [l for l in lines if l.left >= left + width * .08
                     and l.bottom <= top + band and l.top >= top + band * .18]
            anchor = _header_anchor_box(lines, name)
            if anchor and anchor[3] - anchor[1] <= max(38, band * .4):
                self._last_header_lines = [l.text for l in lines]
                self._last_header_ocr_lines = lines
                return True
            if scale is None and self._locate_title(
                    image, name, (left, top, width, height), band, dpi, lines):
                return True
        return False

    def _wide_display_title(self, image, name):
        # At desktop widths the sidebar stays in UI units. Use a verified
        # light-theme divider, never a guessed fraction of a 4K display.
        left, top, width, height = geometry = self._client_geometry()
        if width <= 2560 or height < 350:
            return False
        import numpy as np
        band = image.crop((left + 145, top + 100, left + 860, top + height - 60))
        gray = np.asarray(band.convert("L"))
        edges = ((gray[:, :-1] == 238) & (gray[:, 1:] == 250)).mean(axis=0)
        candidates = np.flatnonzero(edges > .65)
        if len(candidates) != 1:
            return False
        start = left + 146 + int(candidates[0])
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(self._main) or 96
        except (AttributeError, TypeError, ctypes.ArgumentError):
            dpi = 96
        unit = dpi / 96
        roi = (start, top + round(27*unit), min(left+width, start+round(980*unit)),
               top + round(76*unit))
        for scale in (2., 1.5, 2.75):
            if self._probe_title(image, name, geometry, roi, scale/unit):
                return True
        from .line_ocr import recognize
        for l in self._ocr_region(image,roi,scale=2./unit)[:2]:
            if not (start+3 <= l.left <= start+50*unit and l.right < roi[2]-2):
                continue
            pad = round(6*unit)
            txt, score = recognize(image,(l.left-pad,l.top-pad,l.right+pad,l.bottom+pad))
            if score >= .93 and re.fullmatch(re.escape(group_key(name))+r"\([1-9][0-9]{0,4}\)",group_key(txt)):
                self._last_header_lines = [txt]
                self._last_header_ocr_lines = [OcrLine(txt,l.left,l.top,l.right,l.bottom)]
                return True
        return False

    def _header_matches(self, image: Image.Image, name: str) -> bool:
        cached = getattr(self, "_header_probe", None)
        if cached:
            self._header_probe = None
            if cached[:2] == (name, self._client_geometry()) and self._probe_title(image, *cached):
                return True
        return (
            self._header_ok(image, name)
            or self._header_ok_enhanced(image, name)
            or self._wide_display_title(image, name)
            or self._header_ok_wide(image, name)
        )

    def _calibrate_layout_from_header(self, image: Image.Image, name: str) -> bool:
        """Learn pane boundaries from this real window's header + divider.

        Different users have different DPI and window proportions. Once the
        group header is OCR-verified we know its actual left/bottom; the
        conversation crop starts there instead of assuming 0.185/0.075. The
        input-box top is a long full-width horizontal edge near the bottom.
        """
        box = _header_anchor_box(self._last_header_ocr_lines, name)
        if box is None:
            return False
        try:
            left, top, width, height = self._client_geometry()
            hx0, hy0, hx1, hy1 = box
            rx0 = (hx0 - left) / max(1, width)
            ry0 = (hy0 - top) / max(1, height)
            rx1 = (hx1 - left) / max(1, width)
            ry1 = (hy1 - top) / max(1, height)
            if not (min(.05, 190/width) <= rx0 <= 0.75 and 0.0 <= ry0 <= 0.20 and rx1 <= 0.99):
                return False
            line_h = max(0.012, ry1 - ry0)
            content_left = max(.08 if width <= 2560 else 160/width, min(.75, rx0 - min(.004, 10/width)))
            content_top = max(0.03, min(0.25, ry1 + line_h * 0.9))
            content_bottom = detect_message_bottom_ratio(
                image, (left, top, width, height), self._layout.content_bottom
            )
            if content_bottom <= content_top + 0.12:
                content_bottom = self._layout.content_bottom
            self._layout = ChatLayout(
                content_left=content_left,
                content_top=content_top,
                content_right=self._layout.content_right,
                content_bottom=content_bottom,
                header_left=max(0.01, rx0 - 0.012),
                header_top=max(0.0, ry0 - 0.012),
                header_right=min(.995, max(self._layout.header_right, rx1 + .065)),
                header_bottom=min(0.25, ry1 + 0.012),
                source="screenshot",
            )
            self._layout_checked = True
            return True
        except Exception:
            return False

    def _expand_title(self):
        """Expose an ellipsized title after selecting a verified search result."""
        self._check_foreground()
        left, top, width, height = self._client_geometry()
        if width >= 1440 or getattr(self, "_width_restore", None):
            return False
        x, y, r, b = win32gui.GetWindowRect(self._main)
        lo, _, hi, _ = _work_area_for(self._main)
        # Grow right first. On a small display only hide part of the sidebar,
        # never the title or transcript. Restore before the next search.
        grow = min(1440-width, max(0, hi-r) + max(0, x-lo) + min(220, width//5))
        if grow < 32:
            return False
        nx = min(x, hi - (r-x+grow))
        flags = win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE
        win32gui.SetWindowPos(self._main, 0, nx, y, r-x+grow, b-y, flags)
        self._width_restore = ((x,y,r,b), win32gui.GetWindowRect(self._main))
        self._sleep(.35)
        self._check_foreground()
        return True

    def _restore_read_width(self):
        saved = getattr(self, "_width_restore", None)
        if not saved:
            return
        (x,y,r,b), expanded = saved
        self._width_restore = None
        if win32gui.IsWindow(self._main) and win32gui.GetWindowRect(self._main) == expanded:
            win32gui.SetWindowPos(self._main, 0, x, y, r-x, b-y,
                win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)

    def _wait_for_header(self, name: str, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        tries = 0
        while True:
            self._check_foreground()
            image = self._screen()
            self._last_header_image = image
            if (self._verified_page_header(image, name)
                    and self._calibrate_layout_from_header(image, name)):
                self._check_foreground()
                return True
            tries += 1
            if tries == 2 and time.monotonic() < deadline:
                self._expand_title()
            if time.monotonic() >= deadline:
                return False
            self._sleep(0.25)

    def _panel_lines(self, image, scale):
        # The search field and labels are fixed in UI units even when the
        # client is very wide, very tall, or in the minimum window size.
        x,y,width,height = self._client_geometry()
        try:
            unit = (ctypes.windll.user32.GetDpiForWindow(self._main) or 96)/96
        except (AttributeError,TypeError,ctypes.ArgumentError):
            unit = 1.
        box = (x,y+round(26*unit),x+min(width,round(620*unit)),y+min(height,round(390*unit)))
        return self._ocr_region(image,box,scale=max(1.,scale/unit))

    def _pin_search_window(self, hwnd):
        """Bind input to the exact window that supplied the OCR evidence."""
        if (not hwnd or win32gui.GetForegroundWindow() != hwnd
                or (hwnd != self._main and not self._owned_search(hwnd))):
            self._aborted = True
            raise Interrupted("搜索识别期间窗口已切换，未输入群名", cause="窗口切换")
        if hwnd == self._main:
            self._search_active = False
        else:
            self._query_hwnd = hwnd
            self._narrow_sidebar = True
        self._check_foreground()

    def _wait_for_search_popup(self, timeout: float = 4.0) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            self._check_foreground()
            before = win32gui.GetForegroundWindow()
            image = self._screen()
            if before == win32gui.GetForegroundWindow():
                found = (has_search_popup(self._search_lines(image))
                         or has_search_popup(self._panel_lines(image, 1.5))
                         or (deadline - time.monotonic() < 1.5
                             and has_search_popup(self._search_lines_enhanced(image))))
                if found:
                    if getattr(self, "_search_active", False):
                        self._pin_search_window(before)
                    return True
            if time.monotonic() >= deadline:
                return False
            self._sleep(0.2)

    def _scaled_result_lines(self, image, gray, scale):
        x,y,r,b = self._box(SEARCH_LEFT, SEARCH_TOP, SEARCH_RIGHT, SEARCH_BOTTOM)
        limit = int(4000 / scale)
        box = (x,y,min(r,x+limit),min(b,y+limit))
        self._check_foreground()
        color = self._ocr_region(image, box, scale=scale)
        self._check_foreground()
        enhanced = self._ocr_region(gray, box, scale=scale)
        self._check_foreground()
        return color + enhanced

    def _large_result_lines(self, image):
        # Kept for the existing 2.75x offline replay.
        return self._scaled_result_lines(image, ImageOps.autocontrast(ImageOps.grayscale(image)), 2.75)

    def _line_result(self, image, rows, name):
        """Re-read plausible group rows, retaining the original section boundaries."""
        from .line_ocr import recognize
        captions = [l for l in rows if normalize(l.text) in GROUP_SECTION_HEADINGS]
        if not captions:
            return None
        heading = min(captions, key=lambda l: l.top)
        unit = max(8, heading.bottom-heading.top)
        checked = set()
        extra = []
        for row in sorted(rows, key=lambda l: -l.left):
            if not (heading.bottom < row.top < heading.bottom+7*unit and
                    heading.left <= row.left < heading.left+8*unit):
                continue
            key = (row.left,row.top,row.right,row.bottom)
            if key in checked or row.right-row.left < unit:
                continue
            checked.add(key)
            if len(checked)>5:
                break
            if getattr(self, "_prepared", False):
                self._check_foreground()
            pad = max(3,round((row.bottom-row.top)*.3))
            txt, score = recognize(image, (row.left-pad,row.top-pad,row.right+pad,row.bottom+pad))
            recognized = group_key(txt)
            visible = recognized.rstrip(".")
            if score >= .93 and (recognized == group_key(name) or
                    (recognized.endswith("...") and len(visible)>=12
                     and group_key(name).startswith(visible))):
                extra.append(OcrLine(txt,*key))
                continue
            # Wide OCR boxes sometimes include the avatar. Locate the first
            # blank gutter after it; do not strip arbitrary leading letters.
            if len(group_key(name)) < 12:
                continue
            import numpy as np
            start = heading.left + round(1.8*unit)
            stop = min(row.right,heading.left+round(4.4*unit))
            if stop-start < 5:
                continue
            lum = np.asarray(image.crop((start,row.top,stop,row.bottom)).convert("L"))
            gap = re.search("1{4,}", "".join("1" if v else "0" for v in lum.min(axis=0)>222))
            if not gap:
                continue
            cut = start + gap.end()
            if cut >= row.right or cut > row.left+4.5*unit:
                continue
            pad = max(6,pad)
            txt,score = recognize(image,(cut-4,row.top-pad,row.right+pad,row.bottom+pad))
            keytext = group_key(txt)
            prefix = keytext.rstrip(".")
            if score >= .93 and (keytext == group_key(name) or
                    (keytext.endswith("...") and len(prefix)>=12 and group_key(name).startswith(prefix))):
                extra.append(OcrLine(txt,cut,row.top,row.right,row.bottom))
        if extra:
            # Preserve all section boundaries, including chat history counts.
            hit = self._checked_result(image, extra + rows, name)
            if hit:
                for line in extra:
                    if (min(hit.bottom,line.bottom) > max(hit.top,line.top)
                            and min(hit.right,line.right) > max(hit.left,line.left)):
                        return line
        return None

    def _recover_section(self, image, rows):
        # Re-read labels with left padding. Windows OCR sometimes drops
        # the first glyph of a small caption even when the row is intact.
        from .line_ocr import recognize
        if any(normalize(l.text) in GROUP_SECTION_HEADINGS for l in rows):
            return rows
        if not rows:
            return rows
        x,y,width,height = self._client_geometry()
        seen = set()
        for l in rows:
            h = max(8,l.bottom-l.top)
            if not (4*h < l.top-y < 11*h and 5*h < l.left-x < 18*h
                    and h < l.right-l.left <= 9*h):
                continue
            k = (l.left,l.top,l.right,l.bottom)
            if k in seen or len(seen)>=4:
                continue
            seen.add(k)
            txt,score = recognize(image,(l.left-2*h,l.top-h//2,l.right+h,l.bottom+h//2))
            if score >= .96 and normalize(txt) in GROUP_SECTION_HEADINGS:
                return [OcrLine(txt,*k)]+rows
        return rows

    def _inside_avatar(self, image, rows, first, left):
        """Require a heading-aligned, textured icon taller than the name."""
        if not getattr(self, "_main", None):
            return False
        unit = (ctypes.windll.user32.GetDpiForWindow(self._main) or 96) / 96
        x, cy = first.left, first.center[1]
        if not any(normalize(r.text) in GROUP_SECTION_HEADINGS and
                   abs(x - r.left - 44*unit) <= 3*unit and
                   abs(cy - r.center[1] - 47*unit) <= 6*unit for r in rows):
            return False
        # A true prefix begins inside the label. An avatar fragment is
        # left of the gutter and part of an image extending above and below it.
        if not x - 43*unit <= left < x - 9*unit:
            return False
        top, bottom = cy - round(16*unit), cy + round(16*unit)
        right = x - round(9*unit)
        if top < 0 or right-left < 4 or bottom > image.height:
            return False
        bands = ((top, first.top), (first.bottom, bottom))
        if any(b-a < 3 for a,b in bands):
            return False
        if all(image.crop((left,a,right,b)).convert("RGB").getcolors(12) is None
               for a,b in bands):
            return True
        # OCR may include just the solid outer edge of a patterned icon.
        # Verify the whole icon as well as the narrow strip: the strip must
        # continue above AND below the text, next to a blank vertical gutter.
        icon_left = x - round(42*unit)
        if icon_left < 0 or left < icon_left:
            return False
        gap = image.crop((x-round(6*unit),top,x-round(2*unit),bottom)).convert("RGB")
        if any(hi-lo > 22 for lo,hi in gap.getextrema()):
            return False
        bg = gap.getpixel((0,0))
        if image.crop((icon_left,top,right,bottom)).convert("RGB").getcolors(12) is not None:
            return False
        for a,b in bands:
            edge = image.crop((left,a,right,b)).convert("RGB")
            ink = sum(n for n,pixel in edge.getcolors(edge.width * edge.height)
                      if max(abs(c-ref) for c,ref in zip(pixel,bg)) > 22)
            if ink < edge.width * edge.height * .5:
                return False
        return True

    def _verify_year_box(self, image, target, bounds):
        """A possible leading digit needs independent, isolated Windows OCR."""
        x,top,right,bottom = bounds
        h = bottom-top
        margin = max(4, round(.4*h))
        box = (x-margin, top-margin, right+h, bottom+margin)
        if box[0] < 0 or box[1] < 0 or box[2] > image.width or box[3] > image.height:
            return False
        for scale in (2.0, 1.5, 1.0):
            if self._prepared:
                self._check_foreground()
            lines = self._ocr_region(image, box, scale=scale)
            if len(lines) != 1:
                continue
            row = lines[0]
            key = group_key(row.text)
            if key == target and max(abs(row.left-x), abs(row.right-right)) <= h//4:
                return True
            if re.findall(r"\d+", key) != re.findall(r"\d+", target) and re.search(r"\d", key):
                return False
        return False

    def _checked_result(self, image, rows, name):
        """Resolve conflicting OCR of the same pixels, never two distinct names."""
        try:
            return group_result_from_ocr(rows, name, require_unique=True)
        except _AmbiguousLabel as exc:
            if getattr(self,"_prepared",False) and isinstance(image,Image.Image):
                recovered=self._frame_result(image,name,rows)
                if recovered and _same_baseline(recovered,OcrLine("",*exc.bounds)):
                    return recovered
            anchor = OcrLine("", *exc.bounds)
            exact = [r for r in rows if _verified_label(r.text, name) and _same_baseline(anchor, r)
                     and min(anchor.right, r.right) > max(anchor.left, r.left)]
            labels = {group_key(r.text) for r in exact}
            if len(labels) != 1:
                raise
            # For an ellipsized result, require both local reads to reproduce
            # the identical visible prefix AND ellipsis. Never invent the tail.
            target, = labels
            year = bool(re.match(r"^\d{4}-\d{4}[一-鿿]{3}", target))
            dropped = {target[:4]+target[5:], target[:3]+target[5:], target[:4]+target[6:]} if year else set()
            x = min(r.left for r in exact)
            top = min(r.top for r in exact)
            right = max(r.right for r in exact)
            bottom = max(r.bottom for r in exact)
            h = bottom - top
            if h < 8 or h > 64:
                raise
            # Some scales include punctuation from the avatar, or substitute
            # a digit + punctuation for the last two Chinese glyphs. A real
            # extra suffix, a different class number or separate box stays.
            noise = set()
            check_year_box = False
            tol = max(2, h // 5)
            for row in rows:
                label = group_key(row.text)
                if not label or label == target or not _same_baseline(row, anchor):
                    continue
                if year and _year_fragment(row, label, target, x, right, h, tol):
                    noise.add(row)
                    continue
                if abs(row.right - right) > tol:
                    continue
                # Merging a sliver of the icon can also lose the year dash
                # and one adjacent digit. Never substitute a different digit.
                # On narrow panels Windows reads the three dots as mixed
                # punctuation. Only reconcile an icon-contaminated box with
                # an existing ellipsized match. Both clean reads below still
                # have to reproduce every visible character and all dots.
                clipped = _dot_variant(label[1:], target)
                # A digit alone is never disposable. A tiny strip of a
                # textured avatar can be read as both an ideograph and a
                # digit. Require aligned, contradictory icon evidence.
                mixed_icon = (clipped and label[0].isdigit() and any(
                    abs(other.left-row.left) <= tol and abs(other.right-right) <= tol
                    and _same_baseline(other, anchor)
                    and (value := group_key(other.text)) and re.fullmatch("[一-鿿]", value[0])
                    and _dot_variant(value[1:], target) for other in rows))
                digit_edge = (year and not target.endswith("...") and label[0].isdigit()
                              and label[1:] == target)
                avatar = (h // 2 <= x - row.left <= 2*h
                          and (not label[0].isdigit() or mixed_icon or digit_edge)
                          and (label[1:] == target or label[1:] in dropped or clipped)
                          and ((label[1:] == target and unicodedata.category(label[0])[0] in "PS")
                               or self._inside_avatar(image, rows, anchor, row.left)))
                if avatar and digit_edge:
                    check_year_box = True
                missing = abs(row.left-x) <= tol and (label in dropped or _dot_variant(label, target))
                tail = (abs(row.left - x) <= tol and len(target) >= 6
                        and re.fullmatch(r"[一-鿿]{2}", target[-2:])
                        and label[:-2] == target[:-2] and label[-2].isdigit()
                        and unicodedata.category(label[-1]).startswith("P"))
                inserted = (abs(row.left-x) <= tol and len(target) >= 6 and len(label) == len(target)+2
                            and any(label[i].isdigit() and unicodedata.category(label[i+1]).startswith("P")
                                    and re.fullmatch("[一-鿿]{2}", target[i-1:i+1])
                                    and label[:i] == target[:i]
                                    and (label[i+2:] == target[i:] or
                                         (i >= 8 and re.fullmatch("[一-鿿]", label[i+2])
                                          and label[i+3:] == target[i+1:]))
                                    for i in range(1, len(target))))
                # Digit + separator + digit may lose its last digit at one
                # scale. Never override a *different* digit in that position.
                decimal = (abs(row.left-x) <= tol and len(target) == len(label)
                           and any(target[i-1].isdigit() and target[i+1].isdigit()
                                   and unicodedata.category(target[i]).startswith("P")
                                   and unicodedata.category(label[i])[0] in "PS"
                                   and label[i+1].isalpha() and label[:i] == target[:i]
                                   and label[i+2:] == target[i+2:]
                                   for i in range(1, len(target)-1)))
                if avatar or missing or tail or inserted or decimal:
                    noise.add(row)
            if not noise:
                raise
            clean = [r for r in rows if r not in noise]
            hit = group_result_from_ocr(clean, name, require_unique=True)
            if not hit or group_key(hit.text) != target:
                raise
            # Require visible whitespace on both sides, and include a full
            # extra character to the right so a genuine suffix cannot be cut.
            gutter = max(4, round(h*.35))
            if x < gutter or right+h > image.width or top < h//2 or bottom+h//2 > image.height:
                raise
            sides = [image.crop((a, top, b, bottom)).convert("RGB").getextrema()
                     for a,b in ((x-gutter, x-1), (right+2, right+gutter+2))]
            if any(max(a[1], b[1]) - min(a[0], b[0]) > 22 for a,b in zip(*sides)):
                raise
            if check_year_box and not self._verify_year_box(image, target, (x,top,right,bottom)):
                raise
            from .line_ocr import recognize
            for pad in (round(h*.25), round(h*.4)):
                if self._prepared:
                    self._check_foreground()
                text, score = recognize(image, (x-gutter, top-pad, right+h, bottom+pad))
                if not (score >= .96 and group_key(text) == target):
                    # A new highlight can help a weak read. Do not retry a
                    # conflicting name, number or a separate result row.
                    exc.retry_query = score < .96 and group_key(text) in ("", target)
                    raise
            return hit

    def _long_row(self, image, rows, name):
        """Read a split, truncated result as one line after the avatar gutter."""
        if len(group_key(name)) <= 12 or not self._main:
            return None
        from .line_ocr import recognize
        unit = (ctypes.windll.user32.GetDpiForWindow(self._main) or 96) / 96
        recovered, seen = [], set()
        for heading in rows:
            if normalize(heading.text) not in GROUP_SECTION_HEADINGS:
                continue
            x = heading.left + round(44*unit)
            mid = heading.center[1] + round(47*unit)
            if any(abs(x-a) < 4 and abs(mid-b) < 4 for a,b in seen):
                continue
            seen.add((x, mid))
            band = sorted((r for r in rows if abs(r.center[1]-mid) < 8*unit and
                          x-25*unit <= r.left < x+265*unit and 6*unit <= r.bottom-r.top <= 22*unit),
                          key=lambda r: r.left)
            right = x
            merged = []
            for r in band:
                if r.left > right+12*unit:
                    break
                right = max(right, r.right)
                merged.append(r)
            if right-x < 95*unit or right+16*unit >= image.width:
                continue
            top, bottom = min(r.top for r in merged), max(r.bottom for r in merged)
            gutter = round(5*unit)
            margins = [image.crop((a,top,b,bottom)).convert("RGB").getextrema()
                       for a,b in ((x-gutter,x-2), (right+2,right+gutter+2))]
            if any(max(a[1],b[1])-min(a[0],b[0]) > 22 for a,b in zip(*margins)):
                continue
            votes = []
            for pad in (round(3*unit),round(5*unit),round(7*unit)):
                if self._prepared:
                    self._check_foreground()
                txt,score = recognize(image,(x-gutter,top-pad,right+round(9*unit),bottom+pad))
                if score >= .93 and _verified_label(txt, name):
                    votes.append(group_key(txt))
            if len(votes) >= 2 and len(set(votes)) == 1:
                recovered.append(OcrLine(votes[0],x,top,right,bottom))
        if recovered:
            return self._checked_result(image, rows+recovered, name)
        return None

    def _multi_result(self, image, name):
        # Same frame, independent evidence: a heading and a candidate must
        # coexist at one scale. Disagreeing rows are not a safe click target.
        gray = ImageOps.autocontrast(ImageOps.grayscale(image))
        hits, evidence = [], []
        self._result_scales = []
        for scale in (2.75, 1.5):
            rows = self._scaled_result_lines(image, gray, scale)
            hit = self._checked_result(image, rows, name)
            self._result_scales.append((scale, len(rows), hit is not None))
            evidence.extend(rows)
            if hit is not None:
                hits.append(hit)
        if len(hits) == 2:
            a,b = hits
            shared = min(a.bottom,b.bottom) - max(a.top,b.top)
            if (2*shared < max(2,min(a.bottom-a.top,b.bottom-b.top))
                    or min(a.right,b.right) <= max(a.left,b.left)):
                raise VisualError("不同倍率识别到不同群聊位置，已停止选择", "visual_group_not_found",
                                  search_reason="scale_conflict")
        if hits:
            # One scale may have missed a separator or an adjacent digit.
            return self._checked_result(image, evidence, name), evidence
        evidence = self._recover_section(image,evidence)
        return (self._long_row(image, evidence, name)
                or self._line_result(image,evidence,name)), evidence

    def _frame_result(self, image, name, known=()):
        """Resolve the first local result from the full physical label band."""
        from .vision_frames import label_band, consensus
        if not getattr(self,"_prepared",False) or not isinstance(image,Image.Image) or not self._main:
            return None
        unit=(ctypes.windll.user32.GetDpiForWindow(self._main) or 96)/96
        x,y,width,height=self._client_geometry()
        crop=(x,y+round(50*unit),x+min(width,round(500*unit)),y+min(height,round(500*unit)))
        rows=list(known)
        for scale in (2.75,1.5,2.0):
            self._check_foreground()
            rows.extend(self._recover_section(image,self._ocr_region(image,crop,scale=scale)))
        candidates=[]
        for heading in rows:
            if normalize(heading.text) not in GROUP_SECTION_HEADINGS:
                continue
            bounds=None
            for offset in (44,32):
                bounds=label_band(image,heading.left+round(offset*unit),heading.center[1]+round(47*unit),unit)
                if bounds:
                    break
            if not bounds or any(abs(r.top-bounds[1])<4 for r in candidates):
                continue
            label=consensus(image,bounds,unit,group_key,lambda t:_verified_label(t,name))
            if label:
                candidates.append(OcrLine(label,*bounds))
        if not candidates:
            return None
        # Replace OCR hypotheses only for the exact physical label. Retain
        # all other boxes, numeric conflicts, headings and competing rows.
        clean=[]
        for r in rows:
            label=group_key(r.text)
            for hit in candidates:
                if _same_baseline(hit,r) and abs(r.left-hit.left)<=3*unit:
                    # Windows can join an unrelated icon or counter across
                    # the physical gap. Verify that gap on the actual frame.
                    margin=round(20*unit)
                    gap=image.crop((hit.right+2,hit.top,hit.right+margin,hit.bottom)).convert("RGB")
                    blank=all(hi-lo<20 for lo,hi in gap.getextrema())
                    far=any(_same_baseline(other,hit) and other.left-hit.right>18*unit
                            and abs(other.right-r.right)<=3*unit
                            and not re.search(r"\d", group_key(other.text)) for other in rows)
                    if blank and (far or len(hit.text)>=12) and r.right-hit.right>24*unit and not any(
                            c.isdigit() for c in label[len(hit.text):]):
                        if any(a.isdigit() and b.isdigit() and a!=b for a,b in zip(label,hit.text)):
                            return None
                        break
                    # The same year can arrive as two non-overlapping boxes.
                    if r.right<hit.right-5*unit and len(label)>=4 and label[-1:] in ("-",","):
                        if (hit.text[:1].isdigit()
                                and len(label)==5 and hit.text[4:5]==label[-1:]
                                and all(a==b or (a.isalpha() and b.isdigit())
                                        for a,b in zip(label[:4],hit.text[:4]))
                                and any(_same_baseline(other,hit) and 0<=other.left-r.right<=14*unit
                                        and (abs(other.right-hit.right)<=4*unit or
                                             (blank and other.right-hit.right>24*unit))
                                        and group_key(other.text).startswith(hit.text[5:])
                                        and not any(c.isdigit() for c in group_key(other.text)[len(hit.text)-5:])
                                        for other in rows)):
                            break
                if (_same_baseline(hit,r) and hit.left-22*unit<=r.left<=hit.left+3*unit
                        and abs(r.right-hit.right)<=5*unit):
                    if r.left < hit.left-8*unit and self._inside_avatar(image,rows,hit,r.left):
                        label=label[1:]
                    if any(a.isdigit() and b.isdigit() and a!=b
                           for a,b in zip(label,hit.text)) or (
                            label.startswith(hit.text) and label[len(hit.text):].isdigit()):
                        return None
                    break
            else:
                clean.append(r)
        try:
            return group_result_from_ocr(clean+candidates,name,require_unique=True)
        except _AmbiguousLabel as exc:
            # Retry the query with a different highlight, never click the
            # ambiguous row. Both fresh frames still require the same name.
            exc.retry_query = len(candidates)==1
            raise

    def _wait_for_group_result(self, name: str, timeout: float = 5.0) -> OcrLine | None:
        started = time.monotonic()
        deadline = started + timeout
        tried_large = False
        previous_crop = None
        while True:
            self._check_foreground()
            image = self._screen()
            self._last_search_image = image
            # Compare actual pixels, not OCR text. Always process the last
            # frame and the scheduled multi-scale pass even when identical.
            region = self._box(SEARCH_LEFT, SEARCH_TOP, SEARCH_RIGHT, SEARCH_BOTTOM)
            pixels = image.crop(region).tobytes()
            now = time.monotonic()
            if (pixels == previous_crop and now < deadline
                    and (tried_large or now - started < .5)):
                self._sleep(.20)
                continue
            previous_crop = pixels
            direct = self._frame_result(image,name)
            if direct is not None:
                return direct
            lines = self._search_lines(image)
            result = self._checked_result(image, lines, name)
            if result is not None:
                return result
            now = time.monotonic()
            if now >= deadline or (not tried_large and now - started >= .5):
                tried_large = True
                result, large = self._multi_result(image, name)
                if result is not None:
                    return result
                if time.monotonic() >= deadline:
                    break
            self._sleep(0.25)
        return self._search_fallback(image, name, lines, large)

    def _search_fallback(self, image, name, lines, large):
        # Some highlighted / very short names are skipped entirely by OCR
        # on the color screenshot.  Retry once with grayscale autocontrast
        # before declaring the group not found.
        self._check_foreground()
        enhanced = self._search_lines_enhanced(image)
        result = self._checked_result(image, enhanced, name)
        if result is not None:
            return result
        # The highlighted result row may be skipped by both the color and the
        # plain grayscale pass. Sharpening the normal search crop made Windows
        # OCR read the candidate row on a 1918×1078 screen (wide box is only
        # scaled to ~1.7x there and loses the text).
        sharp = ImageOps.autocontrast(ImageOps.grayscale(image)).filter(ImageFilter.SHARPEN)
        search_box = self._box(SEARCH_LEFT, SEARCH_TOP, SEARCH_RIGHT, SEARCH_BOTTOM)
        sharp_lines = self._ocr_region(sharp, search_box, scale=self._ocr_scale_for_box(search_box))
        result = self._checked_result(image, sharp_lines, name)
        if result is not None:
            return result
        # The calibrated search crop misses some layouts (a wider or lower
        # result block, changed DPI, etc.). Retry the same frame with a larger
        # region before giving up; the group-section + group-name + header
        # checks still apply to these candidates.
        self._check_foreground()
        wide_box = self._box(0.0, 0.03, 0.72, 0.72)
        wide = self._ocr_region(image, wide_box, scale=self._ocr_scale_for_box(wide_box))
        result = self._checked_result(image, wide, name)
        if result is not None:
            return result
        self._check_foreground()
        wide_gray = ImageOps.autocontrast(ImageOps.grayscale(image))
        wide_enhanced = self._ocr_region(wide_gray, wide_box, scale=self._ocr_scale_for_box(wide_box))
        result = self._checked_result(image, wide_enhanced, name)
        if result is not None:
            return result
        # One pass may read the 「群聊」 heading while another reads the highlighted
        # candidate name (or one reads only the heading). Merging the OCR boxes
        # from all passes must be tried for matching too, not just for the hint;
        # otherwise a perfectly visible result reports “no matching candidate”.
        wide_sharp = self._ocr_region(sharp, wide_box, scale=self._ocr_scale_for_box(wide_box))
        result = self._checked_result(image, wide_sharp, name)
        if result is not None:
            return result
        self._check_foreground()
        combined = lines + enhanced + sharp_lines + wide + wide_enhanced + wide_sharp + [l for l in large if any(h in normalize(l.text) for h in GROUP_SECTION_HEADINGS)]
        result = self._checked_result(image, combined, name)
        if result is not None:
            return result
        self._last_search_hint = group_search_hint(combined, name)
        self._last_search_lines = list(dict.fromkeys(line.text for line in combined))
        return None

    # ── page interface used by visual.read_group ──────────────────────────

    @staticmethod
    def _same_short_result(first, second, name):
        if (min(first.right, second.right) <= max(first.left, second.left)
                or abs(first.center[1]-second.center[1]) > max(3,(first.bottom-first.top)//2)):
            return False
        return (group_key(first.text) == group_key(second.text)
                and _verified_label(first.text, name))

    def _confirm_group_result(self, first, name):
        """All paths, including fast Windows OCR, must agree with a fresh frame."""
        self._sleep(.15)
        self._check_foreground()
        frame = self._screen()
        self._last_search_image = frame
        direct = self._frame_result(frame,name)
        if direct is not None:
            self._check_foreground()
            if self._same_short_result(first,direct,name):
                return direct
            raise VisualError("两帧搜索结果不一致","visual_group_not_found",search_reason="frame_disagreement")
        hit, evidence = self._multi_result(frame, name)
        self._check_foreground()
        rows = evidence + self._search_lines(frame)
        if hit is not None:
            rows.append(hit)
        second = self._checked_result(frame, rows, name)
        if second is None and isinstance(frame,Image.Image):
            retry=self._search_fallback(frame,name,rows,evidence)
            if retry:
                second=self._checked_result(frame,rows+[retry],name)
        self._check_foreground()
        if not second or not self._same_short_result(first, second, name):
            raise VisualError("两次搜索结果不一致，请手动打开群后选择「读取当前群」",
                              "visual_group_not_found",
                              search_reason="frame_disagreement" if second else "second_missing")
        return second

    def open_group(self, name: str) -> None:
        self._session_title = None
        self._search_active = False
        self._query_hwnd = None
        self._narrow_sidebar = False
        try:
            self._open_checked_group(name)
        finally:
            self._search_active = False
            self._query_hwnd = None

    def _retry_partial_count(self, image, name):
        # The fast 2x path can find the exact name but drop a bracket or
        # misread part of the count. Its loose match short-circuits the wide
        # OCR paths. Re-read that same row before requesting another frame.
        row = _title_line(self._last_header_ocr_lines, name, partial_count=True)
        if row is None or re.fullmatch(r".+\([0-9]+\)", group_key(row.text)):
            return None
        left, top, width, height = geometry = self._client_geometry()
        h = row.bottom - row.top
        pad = max(4, round(.6 * h))
        box = (max(left, row.left - h), max(top, row.top - pad),
               min(left + width, row.right + 2*h), min(top + height, row.bottom + pad))
        for scale in (1.0, 1.25, 1.5):
            if self._probe_title(image, name, geometry, box, scale):
                # _probe_title caches only the crop and scale. Every new
                # frame still needs a fresh exact read and the session check.
                return _strict_title(self._last_header_ocr_lines, name)
        return None

    def _verified_page_header(self, image, name):
        """Keep all fragments on one baseline, including any prefix and suffix."""
        if not group_key(name):
            return False
        stamp=getattr(self,"_title_stamp",None)
        live=getattr(self,"_prepared",False) and isinstance(image,Image.Image)
        if stamp and live:
            identity,geom,band,pixels,row=stamp
            if (identity==(self._main,name,self._session_title) and geom==self._client_geometry()
                    and image.crop(band).tobytes()==pixels):
                self._last_header_ocr_lines=[row]
                return True
        matched=self._header_matches(image,name)
        title = _strict_title(self._last_header_ocr_lines,name) if matched else None
        if matched and title is None:
            title = self._retry_partial_count(image, name)
        if title is None and getattr(self,"_prepared",False) and isinstance(image,Image.Image):
            title=self._read_title_band(image,name)
        if title is None:
            return False
        key = group_key(title.text)
        if self._session_title not in (None, key):
            return False
        self._session_title = key
        self._last_header_ocr_lines = [title]
        if live:
            geom=self._client_geometry()
            x,y,width,height=geom
            band=(x,max(y,title.top-6),x+width,min(y+height,title.bottom+6))
            self._title_stamp=((self._main,name,key),geom,band,image.crop(band).tobytes(),title)
        return True

    def _read_title_band(self,image,name):
        from .vision_frames import consensus
        x,y,width,height=self._client_geometry()
        unit=(ctypes.windll.user32.GetDpiForWindow(self._main) or 96)/96
        band=(x+round(170*unit),y+round(25*unit),x+width,y+round(82*unit))
        self._check_foreground()
        rows=self._ocr_region(image,band,scale=min(2.75,3900/max(1,width)))
        pattern=re.compile(re.escape(group_key(name))+r"\([1-9][0-9]{0,4}\)")
        for row in rows:
            if not 8*unit<=row.bottom-row.top<=24*unit or row.left<band[0]+10*unit:
                continue
            if any(r is not row and _same_baseline(row,r) and
                   max(row.left-r.right,r.left-row.right)<20*unit for r in rows):
                continue
            bounds=row.left,row.top,row.right,row.bottom
            label=consensus(image,bounds,unit,group_key,pattern.fullmatch)
            if label:
                return OcrLine(label,*bounds)
        return None

    def _open_current(self, name):
        self._stage = "核对手动打开的微信群"
        for attempt in range(2):
            if attempt:
                self._sleep(.2)
            self._check_foreground()
            image = self._screen()
            if has_search_popup(self._panel_lines(image, 1.5)):
                self._aborted = True
                raise VisualError("请先关闭微信搜索框，手动打开指定群后再点「读取当前群」",
                                  "visual_search_unavailable")
            verified = self._verified_page_header(image, name)
            self._check_foreground()
            if not verified or (attempt and not self._calibrate_layout_from_header(image, name)):
                self._aborted = True
                raise VisualError("当前群的完整标题、人数或窗口布局无法核验，请打开指定微信群并关闭搜索框后重试",
                                  "visual_title_mismatch")
        self._check_foreground()

    def _result_owner_matches(self, root):
        if self._query_hwnd:
            return root == self._query_hwnd
        if root == self._main:
            return True
        # Some WeChat builds keep keyboard focus on the main window while
        # the row belongs to its own Qt popup. Never allow a foreign window.
        return (win32gui.GetForegroundWindow() == self._main
                and self._owned_search(root, result=True))

    def _open_checked_group(self, name: str) -> None:
        self._title_stamp=None
        self._prepare()
        self._restore_read_width()
        self._avoid_overlays()
        self._accepted_pane = None
        self._layout = ChatLayout()
        self._header_probe = None
        self._header_probes = []
        if self.current_only:
            return self._open_current(name)
        self._stage = f"搜索并打开「{name}」"
        self._check_foreground()
        parts = re.findall(r"[一-鿿]{4,}", name) if len(group_key(name)) >= 12 else []
        fallback = max(parts, key=len)[-6:] if parts else name
        for attempt in range(2):
            if attempt:
                self._stage = f"重试搜索「{name}」"
            self._search_active = False
            self._query_hwnd = None
            self._ctrl_combo(VK_F)
            self._search_active = True
            if not self._wait_for_search_popup():
                self._search_active = False
                # Never send a name when we cannot prove the search box owns
                # focus. Do not press Escape here: with no proven search
                # panel it could affect the normal chat window.
                raise VisualError(
                    "Ctrl+F 后没有识别到搜索面板，未向微信输入群名", "visual_search_unavailable"
                )
            self._stage = f"查找「{name}」的群聊结果"
            # Ctrl+F can preserve the previous query after an interrupted
            # run. The search popup is already OCR-proven, so select-all and
            # delete the old query before typing.
            self._check_foreground()
            self._ctrl_combo(VK_A)
            self._tap(VK_BACK)
            # A punctuation-heavy full name can return only web suggestions.
            # Change only the search key; never the expected identity.
            self._type_text(fallback if attempt else name)
            try:
                result = self._wait_for_group_result(name)
                if result is not None:
                    result = self._confirm_group_result(result, name)
            except VisualError as exc:
                if (isinstance(exc, _AmbiguousLabel) and exc.retry_query
                        and attempt == 0 and fallback != name):
                    result = None  # Close the panel and run the normal second search.
                else:
                    if exc.code == "visual_group_not_found":
                        self._tap(VK_ESCAPE)
                    raise
            if result is not None:
                root = win32gui.GetAncestor(win32gui.WindowFromPoint(result.center), 2)
                if not self._result_owner_matches(root):
                    raise Interrupted("搜索结果不在当前搜索框内", cause="窗口切换")
                self._check_foreground()
                self._click_line(result)
                self._search_active = False
                self._query_hwnd = None
                self._stage = f"核对「{name}」的群聊标题"
                self._sleep(0.45)
                self._settle_result_click()
                if not self._wait_for_header(name, timeout=10.0):
                    self._aborted = True
                    self.dump_header_debug()
                    raise VisualError(
                        "搜索结果的群聊标题与白名单不一致，已停止本轮微信操作",
                        "visual_title_mismatch",
                    )
                return
            # Search panel is still open here; a single Escape closes it.
            self._tap(VK_ESCAPE)
            self._search_active = False
            self._query_hwnd = None
            self._stage = f"搜索不到「{name}」"
            if attempt == 0:
                self._sleep(0.30)
                continue
            debug_path = self.dump_search_debug()
            debug_note = "；失败截图已保存在本机临时目录 notice-visual-debug" if debug_path else ""
            hint = self._last_search_hint or "没有可用的群聊候选"
            raise VisualError(
                f"搜索中没有确认到唯一的「群聊」结果（OCR：{hint}）{debug_note}；可能群名变了或 OCR 不清晰，已跳过",
                "visual_group_not_found", search_reason="no_candidate",
            )

    cycle_deadline = float("inf")

    def page(self, name: str) -> list[str]:
        now=time.monotonic()
        if now>self.cycle_deadline or now-getattr(self,"_previous_read",now)>90:
            self._aborted=True
            raise Interrupted("读取超时或系统休眠，已停止操作微信", cause="超时或休眠")
        self._previous_read=now
        self._stage = f"读取「{name}」的消息页"
        self._check_foreground()
        image = self._screen()
        self._previous_page_image = self._last_page_image
        self._last_page_image = image
        self._check_pane_clear()
        if not self._verified_page_header(image, name):
            # A frame taken during a redraw is not evidence of a different
            # chat. Recheck once and only read the newly validated frame.
            self._sleep(.18)
            image = self._screen()
            self._last_page_image = image
            self._last_header_image = image
            self._check_pane_clear()
            if self._verified_page_header(image, name):
                return self._read_body(image)
            self._aborted = True
            self.dump_header_debug()
            raise VisualError(
                "读取正文时聊天标题发生变化，已停止本轮微信操作",
                "visual_title_mismatch",
            )
        return self._read_body(image)

    def _check_pane_clear(self):
        if not self._prepared or not self._layout_checked:
            return
        lay = self._layout
        box = self._box(lay.content_left, lay.content_top, lay.content_right, lay.content_bottom)
        if self._covering_windows(box):
            raise Interrupted("微信消息区被浮窗遮挡，已保留原进度", cause="窗口遮挡")

    def _time_rows(self, image, box, lines):
        # WeChat centers its time markers, even when the text column is
        # left-aligned. Only restore independently verified time markers.
        from .visual import day_time
        from datetime import datetime
        x,y,r,b = box
        mid = (x+r)//2
        if not lines or r-x < 420 or b-y > 1950 or r > image.width or b > image.height:
            return lines
        now = datetime.now()
        def centered(l):
            return abs(l.center[0]-mid) <= max(18, 2*(l.bottom-l.top))
        if getattr(self, "_prepared", False):
            self._check_foreground()
        strip = (mid-170,y,mid+170,b)
        candidates = self._ocr_region(image,strip,scale=2.)
        if getattr(self,"_prepared",False) and getattr(self,"_main",None):
            from .vision_frames import time_bands, consensus
            unit=(ctypes.windll.user32.GetDpiForWindow(self._main) or 96)/96
            for bounds in time_bands(image,box,unit):
                self._check_foreground()
                txt=consensus(image,bounds,unit,normalize,lambda text:day_time(text,now) is not None)
                if txt:
                    candidates=[*candidates,OcrLine(txt,*bounds)]
        times = [l for l in candidates if centered(l) and day_time(l.text,now)]
        if not times:
            return lines
        other = self._ocr_region(image,strip,scale=min(2.75,3950/(b-y)))
        result = list(lines)
        for row in times:
            h = max(5,row.bottom-row.top)
            same_line = [l for l in other if centered(l)
                         and abs(row.center[1]-l.center[1]) < h/2
                         and min(row.right,l.right)>max(row.left,l.left)]
            primary = day_time(row.text,now)
            if not any(day_time(l.text,now)==primary for l in same_line):
                from .line_ocr import recognize
                txt, score = recognize(image,(row.left-6,row.top-5,row.right+6,row.bottom+5))
                confirmed = day_time(txt,now) if score >= .95 else None
                if confirmed is None:
                    continue
                if confirmed != primary:
                    secondary = [l for l in same_line if day_time(l.text,now)==confirmed]
                    if len(secondary) != 1:
                        continue
                    row = secondary[0]
            overlaps = [l for l in result if abs(row.center[1]-l.center[1]) < h]
            if any(not centered(l) or len(normalize(l.text))>20 or
                   (day_time(l.text,now) and day_time(l.text,now)!=day_time(row.text,now)) for l in overlaps):
                continue
            if hasattr(self,"_confirmed_times"):
                self._confirmed_times.add((row.top,row.left,row.text))
            result = [l for l in result if l not in overlaps]+[row]
        return sorted(result,key=lambda l:(l.top,l.left))

    def _wrapped_tails(self, image, box, lines):
        """Recover short final lines omitted by whole-pane OCR in light bubbles."""
        import numpy as np
        from .line_ocr import recognize
        x,y,r,b = box
        extra = []
        ordered = sorted(lines,key=lambda l:(l.top,l.left))
        for prev,row in zip(ordered,ordered[1:]):
            h = row.bottom-row.top
            pitch = row.top-prev.top
            if not (8 <= h <= 40 and 1.15*h <= pitch <= 2*h and
                    abs(prev.left-row.left)<=3 and min(prev.right-prev.left,row.right-row.left)>10*h):
                continue
            top = row.top+pitch
            if top+h+6>=b or row.left-6<x or any(
                    l.top<top+h and l.bottom>top-2 for l in ordered if l is not row):
                continue
            # Require continuous bubble background and a distinct short ink
            # band following a blank gap, aligned with the preceding text.
            left=row.left-5
            end=min(r,row.left+10*h)
            if end-left<4*h:
                continue
            zone = np.asarray(image.crop((left,top-4,end,top+h+5)).convert("L"))
            if not (np.all(zone[:2]==238) and np.all(zone[-2:]==238)
                    and np.all(zone[:,0]==238)):
                continue
            yy,xx=np.where(zone<170)
            if len(xx)<10 or not 2<=xx.min()<=8 or xx.max()>8*h or np.ptp(yy) < h*.55:
                continue
            lft,rt=left+int(xx.min()),left+int(xx.max())+1
            up,dn=top-4+int(yy.min()),top-3+int(yy.max())
            def read(pad):
                return recognize(image,(lft-pad,up-pad,rt+pad,dn+pad))
            text,score=read(3)
            if score < .97 or not 2<=len(normalize(text))<=10:
                continue
            check,score=read(5)
            if score>=.97 and normalize(text)==normalize(check):
                extra.append(OcrLine(text,lft,up,rt,dn))
        return sorted(ordered+extra,key=lambda l:(l.top,l.left)) if extra else lines

    def _read_body(self, image):
        enhanced = getattr(self, "enhanced_read", False)
        lay = self._layout
        box = self._box(lay.content_left, lay.content_top, lay.content_right, lay.content_bottom)
        scale=1.25 if enhanced else 1.0
        if getattr(self,"_prepared",False) and getattr(self,"_main",None):
            dpi=ctypes.windll.user32.GetDpiForWindow(self._main)
            if 0<dpi<144:
                scale=max(scale,min(192/dpi,3950/max(1,box[2]-box[0],box[3]-box[1])))
        lines = self._ocr_region(
            ImageOps.autocontrast(ImageOps.grayscale(image)) if enhanced else image,
            box,
            scale=scale,
        )
        from .visual import screen_lines
        self._confirmed_times=set()
        texts = screen_lines(self._wrapped_tails(image, box, self._time_rows(image, box, lines)))
        for text in texts:
            if (text.top,text.left,str(text)) in self._confirmed_times:
                text.confirmed_time=True
        if texts or enhanced:
            return texts
        # Poor contrast / dark theme / odd fonts can make the first OCR pass
        # return no text even though the page is fine. Retry once enhanced.
        retry = self._ocr_region(
            ImageOps.autocontrast(ImageOps.grayscale(image)), box, scale=1.25
        )
        return screen_lines(self._wrapped_tails(image, box, self._time_rows(image, box, retry)))

    def history_views(self, rows, now):
        """Alternative transcriptions of the same rows, never a different frame."""
        from .visual import day_time
        from .line_ocr import recognize
        if not rows or not all(hasattr(row,"ocr_box") for row in rows):
            return
        image=self._last_page_image
        if image is None:
            return
        def read(indices, extra, horizontal=0):
            view = list(rows)
            for i in indices:
                row = rows[i]
                if day_time(row, now):
                    continue
                l, t, r, b = row.ocr_box
                h = b - t
                if h < 6 or r - l > 36 * h:
                    continue
                self._check_foreground()
                p = max(3, round(h * .45)) + extra
                x = max(1, p + horizontal)
                txt, score = recognize(image, (l-x, t-p, r+x, b+p))
                if score >= .95 and txt and not day_time(txt, now):
                    view[i] = txt
            return view

        variants = [read(reversed(range(len(rows))), pad) for pad in (0, 1, 2)]
        unstable = [i for i, row in enumerate(rows)
                    if len({normalize(v[i]) for v in variants}) > 1]
        if unstable:
            # Retry only disputed lines. Do not turn copied rows into votes.
            from collections import Counter
            extra = [read(unstable, 1, dx) for dx in (-2, 2, -1, 1)]
            for i in unstable:
                samples = [v[i] for v in variants + extra if v[i] is not rows[i]]
                votes = Counter(map(normalize, samples)).most_common()
                if not votes or votes[0][1] < 3 or votes[0][1] * 2 <= len(samples):
                    continue
                winner = votes[0][0]
                agreeing = [text for text in samples if normalize(text) == winner]
                for k, text in enumerate(agreeing[:3]):
                    variants[k][i] = text
        yield from variants

    def dump_page_debug(self) -> list[str]:
        """Save the last two full screenshots after a page-gap for diagnosis."""

        if os.environ.get("NOTICE_OCR_DEBUG") != "1" or self._last_page_image is None:
            return []
        out = Path(tempfile.gettempdir()) / "notice-visual-debug"
        out.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        paths: list[str] = []
        for suffix, image in (
            ("previous", self._previous_page_image),
            ("last", self._last_page_image),
        ):
            if image is None:
                continue
            path = out / f"pagegap-{stamp}-{suffix}.png"
            image.save(path)
            paths.append(str(path))
        return paths

    def dump_search_debug(self) -> str | None:
        """Save the last search screenshot after both lookup attempts failed."""

        if os.environ.get("NOTICE_OCR_DEBUG") != "1" or self._last_search_image is None:
            return None
        out = Path(tempfile.gettempdir()) / "notice-visual-debug"
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"search-fail-{time.strftime('%Y%m%d-%H%M%S')}.png"
        self._last_search_image.save(path)
        if self._last_search_lines:
            path.with_suffix(".txt").write_text("\n".join(self._last_search_lines), encoding="utf-8")
        return str(path)

    def dump_header_debug(self) -> str | None:
        if os.environ.get("NOTICE_OCR_DEBUG") != "1" or self._last_header_image is None:
            return None
        out = Path(tempfile.gettempdir()) / "notice-visual-debug"
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"header-fail-{time.strftime('%Y%m%d-%H%M%S')}.png"
        self._last_header_image.save(path)
        return str(path)

    max_pages = 40

    def _expand_sparse_pane(self, name, rows):
        """Fit more context before paging across a large image on a short screen."""
        # Repeated short replies offer no unique overlap, even if the OCR
        # line count alone makes this look like a dense page.
        if not rows or self._layout.source != "screenshot":
            return False
        keys = [normalize(text) for text in rows]
        distinct = set(keys)
        if len(distinct) > 5 and (len(distinct) == len(keys)
                                  or sum(len(k) >= 8 for k in distinct) > 5):
            return False
        _, _, _, height = self._client_geometry()
        pane = round(height * (self._layout.content_bottom-self._layout.content_top))
        if pane >= 700 or ctypes.windll.user32.IsZoomed(self._main):
            return False
        self._check_foreground()
        rect = win32gui.GetWindowRect(self._main)
        x,y,r,b = rect
        _,lo,_,hi = _work_area_for(self._main)
        grow = min(1024-pane, hi-lo-(b-y))
        if grow < 80:
            return False
        ny = max(lo, min(y-grow//2, hi-(b-y+grow)))
        if self._covering_windows((x, ny, r, ny+b-y+grow)):
            return False
        saved = getattr(self, "_width_restore", None)
        win32gui.SetWindowPos(self._main, 0, x, ny, r-x, b-y+grow,
                              win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER)
        self._width_restore = (saved[0] if saved else rect, win32gui.GetWindowRect(self._main))
        self._sleep(.4)
        self._header_probe = None
        self._header_probes = []
        self._accepted_pane = None
        if not self._wait_for_header(name, timeout=3):
            self._aborted = True
            raise VisualError("调整窗口后无法核实当前群，保留原进度", "visual_title_mismatch")
        return True

    def latest(self, name):
        from .visual import same_page
        self._step = WHEEL_NOTCHES
        self._distance = 0
        self._verified_bottom = False
        empty = 0
        previous = None
        for attempt in range(5):
            self._scroll(-80)
            if attempt>=2 and getattr(self,"_prepared",False):
                # Animated thumbnails and lazy loading can outlast a wheel
                # event. Let the pane settle before comparing fresh frames.
                self._sleep(.35*(attempt-1))
                self._check_foreground()
            current = self.page(name)
            if attempt == 0 and self._expand_sparse_pane(name, current):
                # The old coordinates and the old screenshot are not page evidence.
                continue
            # A retry also separates two *adjacent* frames by a real scroll.
            # Comparing only disjoint pairs misses A,B | B,A when OCR varies
            # at a cropped edge. Never bridge a changed or empty frame.
            if previous and current and same_page(previous, current):
                self._verified_bottom = True
                self._step = self._page_step(len(current))
                return current
            self._scroll(-12)
            if attempt>=2 and getattr(self,"_prepared",False):
                self._sleep(.45)
                self._check_foreground()
            verified = self.page(name)
            previous = verified
            if not current and not verified and self._layout.source == "screenshot":
                lay = self._layout
                box = self._box(lay.content_left, lay.content_top, lay.content_right, lay.content_bottom)
                x,y,r,b = box
                def blank(im):
                    if im is None or r-x < 150 or b-y < 100:
                        return False
                    lo,hi = im.crop((x+5,y+10,r-5,b-5)).convert("L").getextrema()
                    return lo >= 235 and hi-lo <= 3
                if blank(self._last_page_image) and blank(self._previous_page_image):
                    empty += 1
                    if empty >= 2:
                        raise VisualError("已核对群名，但连续四帧消息区空白，未更新进度", "visual_empty")
                    self._sleep(.6)
                    continue
            empty = 0
            if verified and same_page(current, verified):
                self._verified_bottom = True
                # 1280×720 probe: 11 visible lines, step5 → shared0, step4 →2,
                # step3 →6. Fixed 16 overshoots the whole small pane.
                self._step = self._page_step(len(verified))
                return verified
        raise VisualError("未能确认最新消息位置，保留原进度", "visual_bottom")

    def remember_pane(self, chunk):
        """Retain just one accepted pane in memory, never the last failed retry."""
        lay = self._layout
        box = self._box(lay.content_left, lay.content_top, lay.content_right, lay.content_bottom)
        self._accepted_pane = (box, self._last_page_image.crop(box).convert("L"))
        # Adapt to sparse pages encountered midway, not just the first page.
        self._step = min(self._step + 1, self._page_step(len(chunk)))

    def retry_viewport(self):
        """Reflow once without changing desktop settings or the saved cursor."""
        if not self._prepared or self._aborted or self.current_only:
            return False
        self._check_foreground()
        hwnd=self._main
        x,y,width,height=self._client_geometry()
        if width<1250 or height<760:
            return False
        if height < 940 and ctypes.windll.user32.IsZoomed(hwnd):
            # Keep the available message area and restart at finer steps.
            # Narrowing an already short window hides the tail of long posts.
            self._fine_scroll = True
            self._sleep(.5)
            self._check_foreground()
            return True
        placement=win32gui.GetWindowPlacement(hwnd)
        if ctypes.windll.user32.IsZoomed(hwnd):
            win32gui.ShowWindow(hwnd,win32con.SW_RESTORE)
            self._sleep(.25)
            self._check_foreground()
        a,b,r,d=win32gui.GetWindowRect(hwnd)
        cx,cy,cw,ch=self._client_geometry()
        tw=max(1200,min(1680,round(width*.88)))
        # A short pane needs its full height to retain enough overlap.
        th = height if height < 940 else round(height * .96)
        self._fine_scroll = height < 940
        win32gui.SetWindowPos(hwnd,0,x+(width-tw)//2-(cx-a),y+(height-th)//2-(cy-b),
                              tw+r-a-cw,th+d-b-ch,win32con.SWP_NOACTIVATE|win32con.SWP_NOZORDER)
        old=getattr(self,"_overlay_restore",None)
        self._overlay_restore=(old[0] if old else placement,win32gui.GetWindowRect(hwnd))
        self._sleep(.5)
        self._check_foreground()
        return True

    def registered_join(self, older, previous, accumulated):
        from .vision_frames import register, splice, pixel_prefix
        if not getattr(self,"_accepted_pane",None):
            return None
        box, old = self._accepted_pane
        lay=self._layout
        if box!=self._box(lay.content_left, lay.content_top, lay.content_right, lay.content_bottom):
            return None
        new = self._last_page_image.crop(box).convert("L")
        dy = register(old, new)
        return (splice(list(older), list(previous), accumulated, dy, normalize)
                or pixel_prefix(list(older), list(previous), accumulated, dy,
                                normalize, old, new, box))

    def pixel_overlap(self, older, previous):
        """Validate a sparse, exact boundary line with independently moving pixels."""
        from .visual import normalize, anchor_for
        if not older or not previous or not getattr(self, "_accepted_pane", None):
            return False
        a, b = older[-1], previous[0]
        if not hasattr(a,"top") or not hasattr(b,"top"):
            return False
        key = normalize(a)
        if (len(key) < 10 or len(set(key)) < 6 or key != normalize(b)
                or not anchor_for([key]) or abs(a.left-b.left) > 4
                or list(map(normalize,older)).count(key) != 1
                or list(map(normalize,previous)).count(key) != 1):
            return False
        import numpy as np
        box, accepted = self._accepted_pane
        lay = self._layout
        if box != self._box(lay.content_left, lay.content_top, lay.content_right, lay.content_bottom):
            return False
        old = np.asarray(accepted, dtype=np.int16)
        new = np.asarray(self._last_page_image.crop(box).convert("L"), dtype=np.int16)
        # Require a matching band outside the common OCR row as well, so a
        # repeated sentence with a different neighbor cannot join two pages.
        for dy in range(a.top-b.top-2, a.top-b.top+3):
            if not 10 < dy < len(old)-96:
                continue
            left, right = old[:-dy, 8:-16], new[dy:, 8:-16]
            if left.shape[1] < 100:
                return False
            edges = np.abs(np.diff(left, axis=1)) > 30
            edges[max(0,b.top-box[1]-10):b.top-box[1]+42] = False
            if edges.sum() < 180:
                continue
            delta = np.abs(left-right)
            if (delta > 14).mean() < .005 and (delta[:,:-1][edges] > 14).mean() < .03:
                return True
        return False

    def _page_step(self, count):
        # Dense timestamps, short replies and emojis inflate the line count.
        # Bound movement by actual available message height and font size.
        if getattr(self, "_fine_scroll", False) and self._client_geometry()[3] < 940:
            return 1
        step = wheel_notches_for_visible_lines(count)
        if self._layout.source == "screenshot":
            height = self._client_geometry()[3]
            px = height * (self._layout.content_bottom - self._layout.content_top)
            step = min(step, max(2, int(px / 170)))
        return max(1, (step+1) // 2) if getattr(self, "enhanced_read", False) else step

    def bridge(self):
        remaining = getattr(self, "_remaining_step", self._step)
        if remaining <= 1:
            return
        back = max(1, remaining // 3)
        self._remaining_step = remaining - back
        self._scroll(-back)
        self._distance -= back
        self._step = max(1, int(self._step * 0.7))

    def older(self) -> None:
        self._check_foreground()
        step = getattr(self, "_step", WHEEL_NOTCHES)
        self._verified_bottom = False
        self._remaining_step = step
        self._scroll(step)
        self._distance = getattr(self, "_distance", 0) + step

    def bottom_if_safe(self) -> None:
        try:
            self._return_to_bottom()
        finally:
            self._restore_read_width()

    def _return_to_bottom(self) -> None:
        if self._stop.is_set() or self._aborted or not self._main:
            return
        try:
            if win32gui.GetForegroundWindow() != self._main:
                return
            self._check_input()
            if getattr(self, "_verified_bottom", False):
                return
            for _ in range(1 + getattr(self, "_distance", 0) // 60):
                self._scroll(-80)
        except Interrupted:
            self._aborted = True
            raise
        except Exception:
            # The original failure/interruption is more useful; never mask it.
            return

    def close(self) -> None:
        try:
            self._release_desktop()
        finally:
            self._notice.close()

    def _release_desktop(self) -> None:
        self._restore_read_width()
        saved = getattr(self, "_overlay_restore", None)
        self._overlay_restore = None
        if (saved and win32gui.IsWindow(self._main)
                and win32gui.GetWindowRect(self._main) == saved[1]
                and win32gui.GetForegroundWindow() == self._main):
            win32gui.SetWindowPlacement(self._main, saved[0])
        if not self._prepared:
            return
        try:
            if self._stop.is_set() or self._aborted:
                return
            if win32gui.GetForegroundWindow() != self._main:
                return
            if self._input_tick is not None and self._last_input_tick() != self._input_tick:
                return
            if self._saved_cursor is not None:
                try:
                    win32api.SetCursorPos(self._saved_cursor)
                except Exception:
                    pass
            previous = self._previous_foreground
            if (previous and previous != self._main and win32gui.IsWindow(previous)
                    and win32gui.IsWindowVisible(previous) and not win32gui.IsIconic(previous)):
                fg_tid, _ = win32process.GetWindowThreadProcessId(self._main)
                cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
                try:
                    win32process.AttachThreadInput(cur_tid, fg_tid, True)
                    try:
                        win32gui.SetForegroundWindow(previous)
                    finally:
                        win32process.AttachThreadInput(cur_tid, fg_tid, False)
                except Exception:
                    pass
        finally:
            self._prepared = False
            self._focus_taken = False
