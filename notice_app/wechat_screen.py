"""Read-only Windows desktop adapter for the whitelist WeChat groups.

Automatic: Ctrl+F → type a whitelist name → verify a candidate twice → click.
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
        if re.fullmatch(pattern, group_key(label)):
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


class _FrequentHit(OcrLine):
    """A provisional C-local candidate, never a verified group identity."""


@dataclass(frozen=True)
class _ClippedHit:
    """Ephemeral row evidence, never an identity or a readable chat."""
    row: OcrLine
    avatar: bytes


def _tail_query(name):
    # Leave a long overlap with the visible prefix and retain the actual ending.
    cut = min(7, len(name) // 3 + 1)
    return name[cut:].lstrip()


def _popup_label_rows(image, rows, popup):
    """Keep OCR on the first result separate from the Qt shadow and action icon.

    Only the single-row layout has this geometry. Qt includes the translucent
    shadow in GetWindowRect, so an OCR box can straddle the underlying chat.
    Retain every box touching the label, even a lone digit beside the name.
    """
    if not popup:
        return rows
    x, y, right, bottom = popup
    k = (right-x) / 552
    if not (0 <= x < right <= image.width and 0 <= y < bottom <= image.height and k >= .5):
        return rows
    end = min((r.top for r in rows if _search_end(normalize(r.text))), default=0)
    if not 154*k <= end-y <= 190*k or not any(
        normalize(r.text) in GROUP_SECTION_HEADINGS and 38*k <= r.left-x <= 70*k
        and 16*k <= r.top-y <= 40*k for r in rows
    ):
        return rows

    def uniform_gutter(left, right):
        band = image.crop((x+round(left*k), y+round(80*k), x+round(right*k), y+round(136*k)))
        return all(hi-lo < 30 for lo, hi in band.convert("RGB").getextrema())

    avatar_gap = uniform_gutter(111, 116)
    action_gap = uniform_gutter(444, 461)
    kept = []
    for r in rows:
        left, top = (r.left-x)/k, (r.top-y)/k
        if 70 <= top <= 158:
            if avatar_gap and 44 <= left <= 90 and r.right-x <= 110*k and r.bottom-y <= 139*k:
                continue
            if action_gap and (left >= 511 or (464 <= left <= 475 and 90 <= top <= 104
                                               and r.bottom-y <= 125*k)):
                continue
        kept.append(r)
    return kept


def _clipped_label(image, rows, popup, name, *, suffix=False, reference=None):
    """Read a single clipped label within an owned search popup, excluding chat history."""
    import numpy as np
    from .line_ocr import recognize

    target = group_key(name)
    if not popup or len(target) < 13:
        return None
    x, y, right, bottom = popup
    if not (0 <= x < right <= image.width and 0 <= y < bottom <= image.height):
        return None
    # Qt search results scale with DPI. Only accept the one-row layout bounded
    # by a section caption and the next (history or web) section.
    scale = (right - x) / 552
    rows = _popup_label_rows(image, rows, popup)
    captions = [r for r in rows if normalize(r.text) in GROUP_SECTION_HEADINGS]
    end = min((r.top for r in rows if _search_end(normalize(r.text))), default=0)
    if not captions or not 154*scale <= end-y <= 190*scale:
        return None
    first = captions[0]
    # Opening a result can promote both queries to Most Frequent. This section
    # alone is never enough to authorize a clipped suffix lookup.
    if suffix and normalize(first.text) != "群聊" and reference is None:
        return None
    if any(normalize(r.text) != normalize(first.text) or not _same_baseline(first, r)
           or not 16*scale <= r.top-y <= 40*scale or not 38*scale <= r.left-x <= 70*scale
           for r in captions):
        return None
    for r in rows:
        if first.bottom < r.center[1] < end and normalize(r.text):
            if normalize(r.text).startswith(("联系人", "公众号", "小程序", "文件")):
                return None
            if r.right > x + 112*scale and not 90*scale <= r.center[1]-y <= 128*scale:
                return None

    def bounds(l, t, r, b):
        return (x + round(l*scale), y + round(t*scale), x + round(r*scale), y + round(b*scale))

    region = bounds(112, 72, 454, 145)
    rgb = np.asarray(image.crop(region).convert("RGB"), dtype=np.int16)
    green = (rgb[:, :, 1] - rgb[:, :, 0] > 26) & (rgb[:, :, 1] - rgb[:, :, 2] > 10)
    if not green.any():
        return None
    ink = np.max(abs(rgb - np.median(rgb, axis=(0, 1))), axis=2) > 55

    def box(mask):
        ys, xs = np.where(mask)
        if not len(xs):
            return None
        return OcrLine("", region[0]+int(xs.min()), region[1]+int(ys.min()),
                       region[0]+int(xs.max())+1, region[1]+int(ys.max())+1)

    full, color = box(ink), box(green)
    if (not full or not color or not 114*scale <= full.left-x <= 135*scale
            or not 385*scale <= full.right-x <= 451*scale
            or not 11*scale <= full.bottom-full.top <= 28*scale
            or abs(full.right-color.right) > 6*scale):
        return None
    offset = color.left - full.left
    if (suffix and offset < 30*scale) or (not suffix and abs(offset) > 3*scale):
        return None

    def prefix(row):
        pad = max(1, round(2*scale))
        text, score = recognize(image, (row.left-pad, row.top-pad, row.right+pad, row.bottom+pad))
        match = re.fullmatch(r"(.+?)[.。]{2,}", group_key(text))
        return match[1] if match and .95 <= score <= 1 else ""

    visible = prefix(full)
    if not (12 <= len(visible) < len(target) and target.startswith(visible)):
        return None
    if suffix:
        tail = group_key(_tail_query(name))
        overlap = len(visible) - (len(target) - len(tail))
        if not target.endswith(tail) or overlap < 5 or prefix(color) != tail[:overlap]:
            return None
    avatar = image.crop(bounds(58, 88, 102, 129)).convert("RGB").resize((12, 12))
    if len(avatar.getcolors(144)) < 4:
        return None
    hit = _ClippedHit(OcrLine(visible, full.left, full.top, full.right, full.bottom), avatar.tobytes())
    if reference and (hit.avatar != reference.avatar or hit.row.text != reference.row.text):
        return None
    return hit


def _result_name_matches(text: str, name: str) -> bool:
    """Match a search result row; WeChat truncates long names with an ellipsis."""

    target = group_key(name)
    candidate = group_key(text)
    if target and target == candidate:
        return True
    candidate = re.sub(r"\(\d{1,5}(?:人)?\)$", "", candidate).rstrip()
    if target and target == candidate:
        return True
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


def group_result_from_ocr(lines: list[OcrLine], name: str, *, require_unique=False) -> OcrLine | None:
    """Only exact, unique names in an explicit group section authorize a click.

    The default fuzzy mode is retained for diagnostics, never for selection.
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
    candidates = []
    exact_matches = []
    for section in headings:
        if require_unique and normalize(section.text) != "群聊":
            continue
        h = section.bottom - section.top
        section_end = min((y for y in separators if section.bottom <= y < terminal), default=terminal)
        # A lower row in the same section can rule out uniqueness, but it
        # must never extend the range in which we allow a click.
        click_limit = section.bottom + max(h * 4, typical * 6)
        for row, _ in labels:
            if not section.bottom <= row.top < section_end:
                continue
            if require_unique:
                if not section.left - h <= row.left <= section.left + 8 * max(h, 8):
                    continue
                if group_key(row.text) == target:
                    exact_matches.append(row)
                    if row.top < click_limit:
                        candidates.append(row)
            elif row.top < click_limit and _result_name_matches(row.text, name):
                candidates.append(row)
    if not candidates:
        return None
    first = min(candidates, key=lambda row: (row.top, row.left))
    if not require_unique:
        return first
    for row in exact_matches:
        if not _same_baseline(first, row) or min(first.right, row.right) <= max(first.left, row.left):
            raise VisualError("搜索结果存在多个匹配群，已停止选择", "visual_group_not_found")
    # Windows can put an extra digit in its own box, or one OCR pass may
    # see a suffix the other pass omitted. A substring isn't a unique name.
    for row, label in labels:
        if not label or not _same_baseline(row, first) or group_key(row.text) == target:
            continue
        gap = max(row.left - first.right, first.left - row.right)
        digits = re.findall(r"\d+", label)
        if (-2 <= gap <= max(3, (first.bottom - first.top) // 2)
                or (gap < 0 and (target in group_key(row.text)
                                 or (digits and digits != re.findall(r"\d+", target))))):
            raise VisualError("候选群名的前后缀或编号有歧义，请手动打开目标群后选择「读取当前群」",
                              "visual_group_not_found")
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
    def _move_at(pos, tick):
        # Require a Windows cursor history entry for the actual last input.
        # A wheel, click or keystroke alone must never qualify as pointer drift.
        class Point(ctypes.Structure):
            _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]
        point = Point(pos[0] & 65535, pos[1] & 65535, 0, 0)
        entry = Point()
        count = ctypes.windll.user32.GetMouseMovePointsEx(
            ctypes.sizeof(Point), ctypes.byref(point), ctypes.byref(entry), 1, 1)
        return count == 1 and entry.time == tick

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
            if not self._move_at(pos, tick):
                cause = "非移动输入或无法验证"
                break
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

    def _owned_search(self, hwnd):
        if not hwnd or not (getattr(self, "_search_active", False) or getattr(self, "_inline_search", False)):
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
        return max(0.0, (ctypes.windll.kernel32.GetTickCount() - tick) / 1000.0)

    def _note_own_input(self) -> None:
        # Sample our own input promptly, then keep the rest of the settle
        # interval interruptible instead of absorbing all user input for 300 ms.
        self._sleep(0.05)
        self._remember_input()
        self._sleep(0.25)
        self._check_stop()
        self._check_input()

    def _wait_for_user_quiet(self, seconds: float = 0.25, timeout: float = 1.5) -> None:
        deadline = time.monotonic() + timeout
        while True:
            self._check_stop()
            if self._user_idle_seconds() >= seconds:
                return
            if time.monotonic() >= deadline:
                raise Interrupted("检测到键鼠仍在操作，未开始读取微信；请停止操作后再点「立即同步」")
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
        return _strict_title(lines, name) is not None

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
        if _strict_title(lines, name) is not None:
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
            title = _strict_title(lines, name)
            if title and title.bottom - title.top <= max(38, band * .4):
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
        self._inline_search = hwnd == self._main
        if self._inline_search:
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

    def _result_window(self, point):
        """Some WeChat builds keep keyboard focus on the main window while
        painting the results in a non-activating owned Qt tool window."""
        self._check_foreground()
        hwnd = win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2)
        query = getattr(self, "_query_hwnd", None)
        if query:
            valid = hwnd == query and self._owned_search(hwnd)
        else:
            valid = hwnd == self._main or (
                getattr(self, "_inline_search", False) and self._owned_search(hwnd)
                and win32gui.GetForegroundWindow() == self._main)
        if not valid or not hwnd:
            raise Interrupted("搜索结果不在当前搜索框内", cause="窗口切换")
        return hwnd

    def _popup_rows(self, rows):
        """Use the verified popup bounds to exclude the underlying chat."""
        if not getattr(self, "_inline_search", False) and not getattr(self, "_query_hwnd", None):
            return rows, None
        for row in rows:
            if normalize(row.text) not in GROUP_SECTION_HEADINGS:
                continue
            root = win32gui.GetAncestor(win32gui.WindowFromPoint(row.center), 2)
            if not self._owned_search(root):
                continue
            left, top, right, bottom = win32gui.GetWindowRect(root)
            if not (left <= row.left < right and top <= row.top < bottom):
                continue
            inside = [q for q in rows if left <= q.center[0] < right and top <= q.center[1] < bottom]
            return inside, (left, top, right, bottom)
        return rows, None

    def _highlighted_result(self, image, rows, name):
        """Recover a single green result skipped entirely by Windows OCR."""
        import numpy as np
        from .line_ocr import recognize

        # Mixed results need a bounded single row and an independent local OCR vote.
        rows, popup = self._popup_rows(rows)
        rows = _popup_label_rows(image, rows, popup)
        labels = [(row, normalize(row.text)) for row in rows if row.bottom > row.top]
        captions = [r for r, label in labels if label == "群聊"]
        frequent = not captions
        if frequent:
            captions = [r for r, label in labels if label == "最常使用"]
        if not captions or not group_key(name):
            return None
        heading = min(captions, key=lambda r: r.top)
        h = max(8, heading.bottom - heading.top)
        bottom = min((r.top for r, label in labels if _search_end(label)), default=0)
        web_only = False
        if frequent:
            if not all(_same_baseline(heading, r) for r in captions):
                return None
            if not any(r.top == bottom and (label == "聊天记录" or label.startswith("聊天记录("))
                       for r, label in labels):
                # A recent group with no matching history ends at web search.
                # Require a real owned popup and a second full Windows OCR vote.
                web_only = True
                if not popup or not any(r.top == bottom and "搜索网络结果" in label
                                        for r, label in labels):
                    return None
        if not 5*h <= bottom - heading.bottom <= 10*h:
            return None
        between = [row for row, label in labels if heading.bottom <= row.top < bottom and label]
        if any(normalize(row.text).startswith(("联系人", "公众号", "小程序", "最常使用"))
               or (not frequent and group_key(row.text) == group_key(name)) for row in between):
            return None
        # A single row between captions. Exclude the avatar and search box.
        x, y = heading.left + round(3.5*h), heading.bottom + h
        right = min(popup[2] - h, x + 28*h) if popup else x + 11*h
        if right <= x + h:
            return None

        def ink(left):
            area = image.crop((left, y, right, bottom - h)).convert("RGB")
            rgb = np.asarray(area, dtype=np.int16)
            ys, xs = np.where((rgb[:, :, 1] - rgb[:, :, 0] > 26)
                              & (rgb[:, :, 1] - rgb[:, :, 2] > 10))
            return rgb, ys, xs

        rgb, ys, xs = ink(x)
        if not len(xs):
            return None
        if xs.min() == 0:
            # A one-pixel truncation can move the score below the threshold.
            # Re-sample just the gutter, never expand into the avatar column.
            x -= max(1, h // 3)
            rgb, ys, xs = ink(x)
        if (not len(xs) or xs.min() == 0 or xs.max() == rgb.shape[1]-1
                or ys.min() == 0 or ys.max() == rgb.shape[0]-1):
            return None
        l, t = x + int(xs.min()), y + int(ys.min())
        r, b = x + int(xs.max()) + 1, y + int(ys.max()) + 1
        if not (0.7*h <= b-t <= 1.8*h and h <= r-l <= (27 if popup else 10)*h):
            return None
        # A colored substring (e.g. a class name followed by a black digit)
        # is not proof of the whole label. Reject ink beside or within it.
        band = np.asarray(image.crop((max(0, l-h), t, min(image.width, r+2*h), b))
                          .convert("RGB"), dtype=np.int16)
        background = np.median(rgb, axis=(0, 1))
        contrast = np.abs(band - background).max(axis=2)
        other = (contrast > 60) & (band[:, :, 1]-band[:, :, 0] <= 26)
        # At 150% DPI the last few avatar columns enter the left margin.
        # Only ignore pixels on the avatar side of a clear gutter. A black
        # prefix or suffix touching the name still invalidates the result.
        if popup:
            scale = (popup[2]-popup[0]) / 552
            # A 1 px change in caption height must not move the avatar gutter.
            if 114*scale <= l-popup[0] <= 135*scale and 90*scale <= t-popup[1] <= 115*scale:
                gutter = max(0, min(h-1, popup[0]+round(111*scale) - (l-h)))
                other = other[:, gutter:]
            elif 3.4*h <= l - heading.left <= 4.1*h and not other[:, h//3:h].any():
                other = other[:, h//3:]
        if other.any():
            return None
        cols = np.unique(xs)
        if len(cols) < 2 or np.diff(cols).max() > h:
            return None
        pad = max(2, round((b-t)*(.12 if popup else .18)))
        text, score = recognize(image, (l-pad, t-pad, r+pad, b+pad))
        if not .95 <= score <= 1 or group_key(text) != group_key(name):
            if score >= .95 and re.search(r"[.。…]{2,}$", normalize(text)):
                prefix = normalize(text).rstrip(".。…")
                if len(prefix) >= 6 and normalize(name).startswith(prefix):
                    self._truncated_result = True
            return None
        if frequent:
            # Reject a second row, a split digit, or an OCR label on a different
            # baseline. Repeated passes over the same centered name are harmless.
            hit = _FrequentHit(text, l, t, r, b)
            cx, cy = hit.center
            exact = False
            alternate = False
            for row in between:
                if popup and row.right <= min(l - round(.6*h), heading.left + 3*h) and row.left <= heading.left + h:
                    # Windows OCR sometimes reports the avatar as a text row.
                    continue
                if row.right <= x - h or row.left >= right + h:
                    continue
                if not _same_baseline(hit, row) or not (
                        row.left <= cx < row.right and row.top <= cy < row.bottom):
                    return None
                if group_key(row.text) == group_key(name):
                    exact = True
                elif (not popup or row.left < l - 2*h
                      or abs(row.right-r) > h//2 or row.left > l+h//2):
                    return None
                else:
                    alternate = True
                # A different reading of the very same pixels (occasionally
                # including part of the avatar) cannot supply an exact vote.
            return hit if exact or not (web_only or alternate) else None
        hit = OcrLine(text, l, t, r, b)
        return group_result_from_ocr([hit, *rows], name, require_unique=True)

    def _line_result(self, image, rows, name):
        """Re-read plausible group rows, retaining the original section boundaries."""
        from .line_ocr import recognize
        captions = [l for l in rows if normalize(l.text) in GROUP_SECTION_HEADINGS]
        if not captions:
            return None
        captions.sort(key=lambda l: l.top, reverse=True)
        checked = set()
        extra = []
        for row in sorted(rows, key=lambda l: -l.left):
            heading = next((c for c in captions if c.bottom < row.top), None)
            if heading is None or normalize(heading.text) != "群聊":
                continue
            unit = max(8, heading.bottom-heading.top)
            if not (row.top < heading.bottom+7*unit and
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
            if .93 <= score <= 1 and group_key(txt) == group_key(name):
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
            if .93 <= score <= 1 and group_key(txt) == group_key(name):
                extra.append(OcrLine(txt, cut, row.top, row.right, row.bottom))
        if extra:
            return group_result_from_ocr(extra + rows, name, require_unique=True)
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

    def _multi_result(self, image, name):
        # Same frame, independent evidence: a heading and a candidate must
        # coexist at one scale. Disagreeing rows are not a safe click target.
        gray = ImageOps.autocontrast(ImageOps.grayscale(image))
        hits, evidence = [], []
        self._result_scales = []
        for scale in (2.75, 1.5):
            rows = self._scaled_result_lines(image, gray, scale)
            hit = group_result_from_ocr(rows, name, require_unique=True)
            self._result_scales.append((scale, len(rows), hit is not None))
            evidence.extend(rows)
            if hit is not None:
                hits.append(hit)
        if len(hits) == 2:
            a,b = hits
            shared = min(a.bottom,b.bottom) - max(a.top,b.top)
            if (2*shared < max(2,min(a.bottom-a.top,b.bottom-b.top))
                    or min(a.right,b.right) <= max(a.left,b.left)):
                raise VisualError("不同倍率识别到不同群聊位置，已停止选择", "visual_group_not_found")
        if hits:
            # One scale may have missed a separator or an adjacent digit.
            return group_result_from_ocr(evidence, name, require_unique=True), evidence
        evidence = self._recover_section(image,evidence)
        return self._line_result(image,evidence,name), evidence

    def _read_clipped_pair(self, name, reference=None):
        """Check two fresh frames for each query. A click still requires full header verification."""
        previous = None
        # The popup can expose the caption and label before its lower half
        # has repainted. Retry incomplete initial frames, never a moving pair.
        for attempt in range(4):
            self._sleep(.7 if reference and not attempt else .15)
            self._check_foreground()
            image = self._screen()
            exact, lines = self._multi_result(image, name)
            rows, popup = self._popup_rows(lines + self._search_lines(image))
            if not previous and not exact and (
                not popup or not any(_search_end(normalize(r.text)) for r in rows)
            ):
                continue
            hit = _clipped_label(image, rows, popup, name, suffix=reference is not None, reference=reference)
            if (exact or not hit or (reference and
                    (hit.avatar != reference.avatar or hit.row.text != reference.row.text))):
                raise VisualError("长群名的两次搜索无法确认同一条结果，请打开目标群后选择「读取当前群」",
                                  "visual_group_not_found")
            current = hit, self._result_window(hit.row.center)
            if previous and current != previous:
                raise VisualError("搜索结果发生变化，已停止打开群聊", "visual_group_not_found")
            if previous:
                return current
            previous = current
        raise VisualError("等待搜索结果稳定超时", "visual_group_not_found")

    def _wait_for_group_result(self, name: str, timeout: float = 5.0) -> OcrLine | None:
        self._truncated_result = False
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
            pixels_changed = pixels != previous_crop
            if (not pixels_changed and now < deadline
                    and (tried_large or now - started < .5)):
                self._sleep(.20)
                continue
            previous_crop = pixels
            lines = self._search_lines(image)
            result = group_result_from_ocr(lines, name, require_unique=True)
            if result is not None:
                return result
            now = time.monotonic()
            if now >= deadline or (now - started >= .5 and (not tried_large or pixels_changed)):
                tried_large = True
                result, large = self._multi_result(image, name)
                if result is not None:
                    return result
                first = self._highlighted_result(image, large + lines, name)
                if first is not None:
                    return first
                if len(group_key(name)) >= 13 and (self._truncated_result or
                        _clipped_label(image, *self._popup_rows(large + lines), name)):
                    self._truncated_result = True
                    self._last_search_hint = "群名显示不全，请打开目标群后选择「读取当前群」"
                    return None
                # A slow OCR pass may itself cross the deadline while the
                # panel is still painting. Inspect a final, newly captured frame.
                if now >= deadline:
                    break
            self._sleep(0.25)
        # Some highlighted / very short names are skipped entirely by OCR
        # on the color screenshot.  Retry once with grayscale autocontrast
        # before declaring the group not found.
        self._check_foreground()
        enhanced = self._search_lines_enhanced(image)
        result = group_result_from_ocr(enhanced, name, require_unique=True)
        if result is not None:
            return result
        # The highlighted result row may be skipped by both the color and the
        # plain grayscale pass. Sharpening the normal search crop made Windows
        # OCR read the candidate row on a 1918×1078 screen (wide box is only
        # scaled to ~1.7x there and loses the text).
        sharp = ImageOps.autocontrast(ImageOps.grayscale(image)).filter(ImageFilter.SHARPEN)
        search_box = self._box(SEARCH_LEFT, SEARCH_TOP, SEARCH_RIGHT, SEARCH_BOTTOM)
        sharp_lines = self._ocr_region(sharp, search_box, scale=self._ocr_scale_for_box(search_box))
        result = group_result_from_ocr(sharp_lines, name, require_unique=True)
        if result is not None:
            return result
        # The calibrated search crop misses some layouts (a wider or lower
        # result block, changed DPI, etc.). Retry the same frame with a larger
        # region before giving up; the group-section + group-name + header
        # checks still apply to these candidates.
        self._check_foreground()
        wide_box = self._box(0.0, 0.03, 0.72, 0.72)
        wide = self._ocr_region(image, wide_box, scale=self._ocr_scale_for_box(wide_box))
        result = group_result_from_ocr(wide, name, require_unique=True)
        if result is not None:
            return result
        self._check_foreground()
        wide_gray = ImageOps.autocontrast(ImageOps.grayscale(image))
        wide_enhanced = self._ocr_region(wide_gray, wide_box, scale=self._ocr_scale_for_box(wide_box))
        result = group_result_from_ocr(wide_enhanced, name, require_unique=True)
        if result is not None:
            return result
        # One pass may read the 「群聊」 heading while another reads the highlighted
        # candidate name (or one reads only the heading). Merging the OCR boxes
        # from all passes must be tried for matching too, not just for the hint;
        # otherwise a perfectly visible result reports “no matching candidate”.
        wide_sharp = self._ocr_region(sharp, wide_box, scale=self._ocr_scale_for_box(wide_box))
        result = group_result_from_ocr(wide_sharp, name, require_unique=True)
        if result is not None:
            return result
        self._check_foreground()
        combined = lines + enhanced + sharp_lines + wide + wide_enhanced + wide_sharp + large
        result = group_result_from_ocr(combined, name, require_unique=True)
        if result is not None:
            return result
        self._last_search_hint = group_search_hint(combined, name)
        labels = {normalize(line.text) for line in combined}
        if "最常使用" in labels and "群聊" not in labels:
            self._last_search_hint = "最常使用分区未找到可复核的唯一完整群名。请手动打开目标群，在「微信同步完整度」中选「读取当前群」"
        if self._truncated_result:
            self._last_search_hint = "微信把长群名显示为省略号，无法核对全名。请手动打开目标群，选择「读取当前群」"
        self._last_search_lines = list(dict.fromkeys(line.text for line in combined))
        return None

    # ── page interface used by visual.read_group ──────────────────────────

    @staticmethod
    def _same_short_result(first, second, name):
        key = group_key(name)
        if isinstance(first, _FrequentHit) != isinstance(second, _FrequentHit):
            return False
        if isinstance(first, _FrequentHit):
            # Each frame must put the click center inside the other frame’s label.
            for a, b in ((first, second), (second, first)):
                cx, cy = a.center
                if not (b.left <= cx < b.right and b.top <= cy < b.bottom):
                    return False
        if (min(first.right, second.right) <= max(first.left, second.left)
            or abs(first.center[1]-second.center[1]) > max(3,(first.bottom-first.top)//2)):
            return False
        for row in (first,second):
            if not key or group_key(row.text) != key:
                return False
        return True

    def _confirm_group_result(self, first, name):
        """All paths, including fast Windows OCR, must agree with a fresh frame."""
        self._sleep(.15)
        self._check_foreground()
        frame = self._screen()
        self._last_search_image = frame
        hit, evidence = self._multi_result(frame, name)
        self._check_foreground()
        rows = evidence + self._search_lines(frame)
        if hit is not None:
            rows.append(hit)
        second = group_result_from_ocr(rows, name, require_unique=True)
        if second is None:
            second = self._highlighted_result(frame, rows, name)
        self._check_foreground()
        if not second or not self._same_short_result(first, second, name):
            raise VisualError("搜索结果未通过两次完整群名核验，请手动打开群后选择「读取当前群」",
                              "visual_group_not_found")
        return second

    def open_group(self, name: str) -> None:
        self._session_title = None
        self._search_active = False
        self._query_hwnd = None
        self._narrow_sidebar = False
        try:
            self._open_checked_group(name)
        finally:
            self._inline_search = False
            self._search_active = False
            self._query_hwnd = None

    def _verified_page_header(self, image, name):
        """Keep all fragments on one baseline, including any prefix and suffix."""
        if not group_key(name) or not self._header_matches(image, name):
            return False
        title = _strict_title(self._last_header_ocr_lines, name)
        if title is None:
            return False
        key = group_key(title.text)
        if self._session_title not in (None, key):
            return False
        self._session_title = key
        self._last_header_ocr_lines = [title]
        return True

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

    def _open_checked_group(self, name: str) -> None:
        self._prepare()
        self._restore_read_width()
        self._accepted_pane = None
        self._layout = ChatLayout()
        self._header_probe = None
        self._header_probes = []
        if self.current_only:
            return self._open_current(name)
        clipped = None
        self._stage = f"搜索并打开「{name}」"
        self._check_foreground()
        for attempt in range(2):
            if attempt:
                self._stage = f"重试搜索「{name}」"
            self._search_active = False
            self._query_hwnd = None
            self._inline_search = False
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
            query = name
            if clipped:
                query = _tail_query(name)
            elif attempt and len(group_key(name)) >= 12:
                parts = re.findall(r"[一-鿿]{4,}", name)
                if parts:
                    query = max(parts, key=len)[-6:]
            self._type_text(query)
            try:
                if clipped:
                    hit, first_window = self._read_clipped_pair(name, clipped)
                    result = hit.row
                else:
                    result = self._wait_for_group_result(name)
                    if result is not None:
                        first_window = self._result_window(result.center)
                        result = self._confirm_group_result(result, name)
                    elif not attempt and getattr(self, "_truncated_result", False) and len(group_key(name)) >= 13:
                        clipped, _ = self._read_clipped_pair(name)
            except VisualError as exc:
                if exc.code == "visual_group_not_found":
                    self._tap(VK_ESCAPE)
                raise
            if result is not None:
                if self._result_window(result.center) != first_window:
                    raise Interrupted("搜索结果不在当前搜索框内", cause="窗口切换")
                self._check_foreground()
                self._click_line(result)
                self._inline_search = False
                self._search_active = False
                self._query_hwnd = None
                self._stage = f"核对「{name}」的群聊标题"
                self._sleep(0.45)
                self._settle_result_click()
                verified = self._wait_for_header(name, timeout=10.0)
                if verified and clipped:
                    self._sleep(.2)
                    self._check_foreground()
                    verified = self._verified_page_header(self._screen(), name)
                    self._check_foreground()
                if not verified:
                    self._aborted = True
                    self.dump_header_debug()
                    raise VisualError(
                        "搜索结果的群聊标题与白名单不一致，已停止本轮微信操作",
                        "visual_title_mismatch",
                    )
                return
            # Search panel is still open here; a single Escape closes it.
            self._tap(VK_ESCAPE)
            self._inline_search = False
            self._search_active = False
            self._query_hwnd = None
            if not clipped and getattr(self, "_truncated_result", False):
                raise VisualError(self._last_search_hint, "visual_group_not_found")
            self._stage = f"搜索不到「{name}」"
            if attempt == 0:
                self._sleep(0.30)
                continue
            debug_path = self.dump_search_debug()
            debug_note = "；失败截图已保存在本机临时目录 notice-visual-debug" if debug_path else ""
            hint = self._last_search_hint or "没有可用的群聊候选"
            raise VisualError(
                f"搜索中没有确认到唯一的「群聊」结果（OCR：{hint}）{debug_note}；可能群名变了或 OCR 不清晰，已跳过",
                "visual_group_not_found",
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
        if not self._verified_page_header(image, name):
            # A frame taken during a redraw is not evidence of a different
            # chat. Recheck once and only read the newly validated frame.
            self._sleep(.18)
            image = self._screen()
            self._last_page_image = image
            self._last_header_image = image
            if self._verified_page_header(image, name):
                return self._read_body(image)
            self._aborted = True
            self.dump_header_debug()
            raise VisualError(
                "读取正文时聊天标题发生变化，已停止本轮微信操作",
                "visual_title_mismatch",
            )
        return self._read_body(image)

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
            if any(not centered(l) or len(normalize(l.text))>20 or day_time(l.text,now) for l in overlaps):
                continue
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
        lines = self._ocr_region(
            ImageOps.autocontrast(ImageOps.grayscale(image)) if enhanced else image,
            box,
            scale=1.25 if enhanced else 1.0,
        )
        from .visual import screen_lines
        texts = screen_lines(self._wrapped_tails(image, box, self._time_rows(image, box, lines)))
        if texts or enhanced:
            return texts
        # Poor contrast / dark theme / odd fonts can make the first OCR pass
        # return no text even though the page is fine. Retry once enhanced.
        retry = self._ocr_region(
            ImageOps.autocontrast(ImageOps.grayscale(image)), box, scale=1.25
        )
        return screen_lines(self._wrapped_tails(image, box, self._time_rows(image, box, retry)))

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

    def latest(self, name):
        from .visual import same_page
        self._step = WHEEL_NOTCHES
        self._distance = 0
        self._verified_bottom = False
        empty = 0
        for _ in range(5):
            self._scroll(-80)
            current = self.page(name)
            self._scroll(-12)
            verified = self.page(name)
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
        step = wheel_notches_for_visible_lines(count)
        if self._layout.source == "screenshot":
            height = self._client_geometry()[3]
            px = height * (self._layout.content_bottom - self._layout.content_top)
            step = min(step, max(2, int(px / 115)))
        return max(1, (step+1) // 2) if getattr(self, "enhanced_read", False) else step

    def bridge(self):
        remaining = getattr(self, "_remaining_step", self._step)
        if remaining <= 1:
            return
        # Two bridge attempts: halve the offset, then leave a one-notch
        # overlap probe. Never cross the last verified page.
        target = 1 if getattr(self, "_bridge_used", False) else remaining // 2
        self._bridge_used = True
        back = remaining - target
        self._remaining_step = remaining - back
        self._scroll(-back)
        self._distance -= back
        self._step = max(1, int(self._step * 0.7))

    def older(self) -> None:
        self._check_foreground()
        step = getattr(self, "_step", WHEEL_NOTCHES)
        self._verified_bottom = False
        self._bridge_used = False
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
