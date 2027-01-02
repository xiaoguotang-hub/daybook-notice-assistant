"""WeChat OCR pages, verified titles and incremental anchors.

This module is deliberately free of Windows/GUI imports so the page and
incremental logic can be tested offline.  A desktop adapter supplies pages as
plain ordered text lines (see ``wechat_screen.py``).
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher

from notice_parser.ingest import LoadedInput, RawEnvelope

VISUAL_ACCOUNT = "local:wechat-visual"
# 15-notch scrolls are smaller (safer overlap) than the earlier 20-notch
# steps; allow more pages so the 7-day coverage still has room.
MAX_PAGES = 16
FRESH_DAYS = 7
MAX_GROUP_NAME = 80


class VisualError(Exception):
    """A short, safe message for the dashboard."""

    def __init__(self, message: str, code: str = "visual_error", *, search_reason: str | None = None):
        super().__init__(message)
        self.code = code
        self.search_reason = search_reason


class Interrupted(VisualError):
    """The user or another window took control of the desktop."""

    def __init__(self, message: str = "桌面状态改变，微信读取已安全停止", *, cause="桌面状态变化"):
        self.cause = cause
        super().__init__(message, "visual_interrupted")


def is_visual(source) -> bool:
    return source["source"] == "wechat" and source["account_id"] == VISUAL_ACCOUNT


def normalize(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()


def group_key(name: str) -> str:
    text = normalize(name).translate(str.maketrans("“”‘’", '""' + "''"))
    text = re.sub(r"(?<=\d)[·一—.](?=\d{4}学年)", "-", text)
    return text.replace("、", ",").replace("4,0大家庭", "4.0大家庭")


def valid_title(title: str, name: str) -> bool:
    """A verified group header is the exact whitelist name plus "(人数)"."""

    text = group_key(title)
    key = group_key(name)
    match = re.fullmatch(r"(.+?)\((\d{1,5})\)", text)
    if match and match[1] == key:
        return True
    # OCR can drop one bracket or misread a member-count digit. Real 1280×720
    # header: 「示例…代表 (104)」 -> 「…代表 0 04 ）」. Accept a suffix
    # that is only a bracket + 1–5 digits/confusable glyphs (and at least one
    # real digit + one bracket); a different name prefix / trailing text
    # still never matches.
    if text.startswith(key):
        suffix = text[len(key):]
        loose = re.fullmatch(r"[（(]?([0-9OoIl|]{1,5})[）)]?", suffix)
        return bool(
            loose and any(ch.isdigit() for ch in loose.group(1))
            and any(bracket in suffix for bracket in "()（）")
        )
    return False


def group_row(name: str) -> tuple[str, str, str]:
    name = name.strip()
    if (
        not name
        or len(name) > MAX_GROUP_NAME
        or any(ch in name for ch in "\r\n\t")
        or not name.isprintable()
    ):
        raise ValueError("请填写单行微信群全名，不含末尾人数")
    key = hashlib.sha256(group_key(name).encode()).hexdigest()[:20]
    return VISUAL_ACCOUNT, "visual_" + key, name


@dataclass(frozen=True)
class Line:
    text: str
    x: int
    y: int
    right: int
    bottom: int


def _repair_ocr_time(value: str) -> str:
    """Fix a few common digit lookalikes, only for short time-marker lines."""

    if len(value) > 40 or ":" not in value:
        return value
    table = str.maketrans(
        {
            "]": "1",
            "|": "1",
            "!": "1",
            "I": "1",
            "l": "1",
            "O": "0",
            "o": "0",
            "S": "5",
            "巧": "25",
            "〇": "0",
        }
    )
    return value.translate(table)


def day_time(text: str, now: datetime) -> datetime | None:
    """Parse one visible WeChat time marker.

    WeChat displays markers such as ``14:36``, ``昨天 14:36``,
    ``星期三 14:36`` and ``2026年11月25日 14:36``.  OCR confidence for
    digits is imperfect; the small repair table only applies to short lines
    that contain a colon.  A failed parse is intentionally treated as
    "no reliable time", never as the capture time.
    """

    value = normalize(text)
    for candidate in (value, _repair_ocr_time(value)):
        match = re.fullmatch(
            r"(?:(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日|"
            r"(昨天|前天|今天|星(?:期)?[一二三四五六日天]|周[一二三四五六日天]))?"
            r"(上午|下午|晚上|傍晚|中午|凌晨|早上|早晨)?"
            r"(\d{1,2}):(\d{2})",
            candidate,
        )
        if not match:
            continue
        year, month, day, weekday, half, hour, minute = match.groups()
        try:
            h = int(hour)
            if h > 23 or int(minute) > 59:
                continue
            if half in ("下午", "晚上", "傍晚") and h < 12:
                h += 12
            elif half == "中午" and h < 11:
                h += 12
            dt = now.replace(hour=h, minute=int(minute), second=0, microsecond=0)
            if month:
                dt = dt.replace(year=int(year or now.year), month=int(month), day=int(day))
                if not year and dt > now + timedelta(days=1):
                    dt = dt.replace(year=now.year - 1)
            elif weekday:
                offset = {"昨天": 1, "前天": 2, "今天": 0}.get(weekday)
                if offset is None:
                    day_char = "日" if weekday[-1] == "天" else weekday[-1]
                    offset = (now.weekday() - "一二三四五六日".index(day_char)) % 7
                dt -= timedelta(days=offset)
            return dt if dt <= now + timedelta(minutes=5) else None
        except ValueError:
            continue
    return None


def fingerprint(text: str) -> str:
    return hashlib.sha256(normalize(text).encode()).hexdigest()[:24]


def _critical(text):
    return re.findall(r"\d+|[零〇一二三四五六七八九十百千万两半]|星期天|周天|[东西南北]|[\u4e00-\u9fff]{1,4}校区|上午|下午|早上|中午|晚上|今晚|明早|明天|今天|后天|线上|线下|必须|自愿|禁止|无需|取消|不再|延期|提前|恢复|增加|减少|更正|不",text)


def _same_ocr_line(a: str, b: str) -> bool:
    if a == b:
        return True
    if _critical(a)!=_critical(b):
        return False
    shorter = min(len(a), len(b))
    if shorter < 4:
        return False
    # Real example: 「国际处」 was OCR'd as 「国阝示处」 (0.857).  Longer
    # lines tolerate a slightly bigger edit; short lines stay strict.
    threshold = 0.82 if shorter >= 8 else 0.90
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= threshold


def layout_join(older, previous, accumulated, now=None):
    """Find a common cut using rows that moved together between two screenshots."""
    # A checkpoint restored from JSON has plain strings (ScreenText metadata
    # such as .top/.left is not serialized). Without coordinates we cannot
    # do a layout join; fall back to the normal text-overlap merge instead of
    # crashing with AttributeError on retry after a page gap.
    if not older or not previous or not hasattr(older[0], "top") or not hasattr(previous[0], "top"):
        return None
    left, right = [list(map(normalize, rows)) for rows in (older, previous)]
    pairs = []
    for i, text in enumerate(left):
        if len(text) < 2 or left.count(text) != 1 or right.count(text) != 1:
            continue
        j = right.index(text)
        dy = older[i].top - previous[j].top
        if dy > 10 and abs(older[i].left - previous[j].left) <= 10:
            pairs.append((i, j, dy))
    if not pairs:
        return None
    aligned = max(([p for p in pairs if abs(p[2]-dy) <= 6] for _, _, dy in pairs), key=len)
    if len(aligned) < 3 or any(a[1] >= b[1] for a,b in zip(aligned, aligned[1:])):
        return None
    if not any(len(left[i]) >= 4 and anchor_for([left[i]], now) for i,_,_ in aligned):
        return None
    kept = list(map(normalize, accumulated[:len(previous)]))
    for i,j,_ in sorted(aligned, key=lambda p:abs(p[0]-aligned[len(aligned)//2][0])):
        if kept[:j+1] != right[:j+1]:
            continue
        # Only trim protected rows when the other view actually retained them.
        if any(re.search(r"提交|截止|报名|取消|务必|延期|提前|\d{1,2}[:月日点]", t)
               and discarded.count(t) > saved.count(t)
               for discarded,saved in ((left[i:], kept[j:]),(right[:j],left[:i]))
               for t in discarded):
            continue
        return older[:i] + accumulated[j:]
    return None


def merge_page(older: list[str], newer: list[str], *, min_overlap: int = 1, now=None,
               evidence: dict | None = None) -> tuple[list[str], bool]:
    """Keep reading order and remove only a suffix/prefix overlap.

    The very first line at the top of the newer screenshot can be clipped by
    the viewport and OCR'd as garbage (e.g. ``@所有人`` -> ``伊丌1丬丿``).
    In the older screenshot that same line is fully visible.  We therefore
    try small skips (0..2 lines) at the newer top boundary, pick the largest
    valid overlap, and only then fall back to 90%-similar fuzzy lines.
    Callers may require ``min_overlap`` rows to avoid joining on a single
    repeated sender/timestamp line when the scroll actually jumped.
    """

    left = [normalize(t) for t in older]
    right = [normalize(t) for t in newer]
    best: tuple[int, int, int, int] | None = None  # size, exact, -(skip+tail), -skip
    # The clipped part can be several lines (a long top message was cut by
    # the viewport and OCR'd as 4 garbled rows in a real 理论 screenshot).
    # Search all boundary trims; the largest valid overlap wins, exact
    # matches beat fuzzy, then the smallest boundary trim wins.
    for skip in range(0, len(right) - min_overlap + 1):
        for tail in range(0, len(left) - min_overlap + 1):
            maximum = min(len(left) - tail, len(right) - skip)
            for size in range(maximum, min_overlap - 1, -1):
                a = left[len(left) - tail - size:len(left) - tail]
                b = right[skip:skip + size]
                exact = a == b
                fuzzy = exact or all(_same_ocr_line(x, y) for x, y in zip(a, b))
                if not fuzzy:
                    continue
                discarded = (left[-tail:] if tail else []) + right[:skip]
                if any(re.search(r"提交|截止|报名|取消|务必|延期|提前|\d{1,2}[:月日点]", t) for t in discarded):
                    continue
                if min_overlap >= 2 and not anchor_for(a, now):
                    continue
                # Repeated template lines are not proof that the two viewports
                # overlap at this boundary.  With a real clock (unlike small
                # synthetic unit fixtures), require at least one overlap row
                # that is unique on both pages.
                if (now is not None and not any(
                        left.count(t) == 1 and right.count(t) == 1 for t in a)):
                    continue
                rank = (size, 1 if exact else 0, -(skip + tail), -skip)
                if best is None or rank > best:
                    best = rank
                break
    if best is not None:
        size, exact_best, negative_total, negative_skip = best
        total = -negative_total
        skip = -negative_skip
        tail = total - skip
        if evidence is not None:
            evidence.update(size=size, skip=skip, tail=tail, exact=bool(exact_best),
                            discarded=skip + tail)
        return older[:len(older) - tail - size] + newer[skip:], True
    return older + newer, False


def same_page(a: list[str], b: list[str]) -> bool:
    """Detect a scroll that did not move (including small OCR noise).

    Hitting the top of the history is not a page gap: the same lines can be
    returned twice with slightly different OCR.  Treat only near-identical
    pages as unchanged; a page that really scrolled has a different tail/head.
    """

    left = [normalize(t) for t in a]
    right = [normalize(t) for t in b]
    if left == right:
        return True
    if [_critical(t) for t in left if _critical(t)] != [_critical(t) for t in right if _critical(t)]:
        return False
    if any(re.search("提交|报名|截止|务必|通知", t) for t in set(left)^set(right)):
        return False
    if not left or not right or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        # Small screens: one noisy OCR line can lower the sequence ratio a
        # lot, while most positions are still identical. A real scroll shifts
        # positions, so a line-by-line comparison distinguishes the two.
        matched = sum(1 for x, y in zip(left, right) if _same_ocr_line(x, y))
        if matched >= max(1, (len(left) * 7 + 9) // 10):
            return True
    return SequenceMatcher(None, left, right, autojunk=False).ratio() >= 0.97


def checkpoint_page_same(a, b) -> bool:
    """Strict equality for resuming a saved page boundary.

    The tolerant same_page() heuristic is appropriate while polling for the
    bottom, but not for accepting a checkpoint: a long page plus one new short
    message can still exceed its 0.97 similarity.  A false mismatch merely
    rereads the group; a false match could resume from a stale view.
    """

    return [normalize(x) for x in a] == [normalize(x) for x in b]


_ANCHOR_UI_NOISE = (
    "跳转到最新消息",
    "回到最新消息",
    "回到最新",
    "以下为新消息",
    "以下是新消息",
    "查看更多消息",
    "没有更多消息",
)


def anchor_for(lines: list[str], now: datetime | None = None) -> list[str]:
    """Pick stable content lines (no timestamps / UI hints) for the anchor.

    Real failure: the last five OCR lines were three join notices plus
    「跳转到最新消息」 and 「星日20:55」.  On the next run the floating jump
    button was gone, so no suffix of that anchor could ever match.  Relative
    time labels (昨天/星期X) also change across days, so they are excluded
    when ``now`` is supplied.
    """

    usable: list[str] = []
    for text in lines:
        norm = normalize(text)
        if not norm or any(noise in norm for noise in _ANCHOR_UI_NOISE):
            continue
        if now is not None and day_time(text, now) is not None:
            continue
        if not re.fullmatch(r"(?:收到|好的?|了解|明白|谢谢|ok|接龙|[+＋]1|1)[!。,.]*", norm):
            usable.append(norm)
    return usable[-5:]


def _anchor_hash(anchor):
    return hashlib.sha256("\n".join(normalize(t) for t in anchor).encode()).hexdigest()[:24]


def anchor_context_for(lines, anchor, now, end=None):
    """Remember enough to disambiguate a weaker anchor match next time.

    The time comes from the last *visible* separator before the anchor.  It is
    never capture time.  A caller only trusts this when the anchor hash also
    matches, so stale metadata after a reset or rename is harmless.
    """

    if not anchor:
        return None
    stop = len(lines) if end is None else min(len(lines), max(0, int(end)))
    seen = None
    for i in range(stop - 1, -1, -1):
        marker = day_time(lines[i], now)
        if marker is not None:
            seen = marker.isoformat(timespec="seconds")
            break
    return {"version": 1, "anchor_hash": _anchor_hash(anchor), "time": seen}


def _context_confirms(context, anchor, original, original_end, now):
    if not isinstance(context, dict) or context.get("version") != 1:
        return False
    if context.get("anchor_hash") != _anchor_hash(anchor):
        return False
    seen = None
    for i in range(min(len(original), original_end) - 1, -1, -1):
        marker = day_time(original[i], now)
        if marker is not None:
            seen = marker.isoformat(timespec="seconds")
            break
    return seen is not None and seen == context.get("time")


def _anchor_match(lines, anchor):
    """Match an anchor and return (end, grade, info).

    ``full`` is the complete saved anchor (including a legitimately one-line
    anchor).  ``suffix`` and ``single`` are candidates only; callers must not
    advance an incremental cursor on them without extra confirmation.
    """

    norm = [normalize(t) for t in lines]
    clean = anchor_for(anchor)
    info = {"grade": "none", "matched": 0, "candidates": 0, "ambiguous": False}
    if not clean:
        return None, info
    sizes = [1] if len(clean) == 1 else range(len(clean), 1, -1)
    for size in sizes:
        tail = clean[-size:]
        hits = [i for i in range(len(norm) - size + 1)
                if all(_same_ocr_line(norm[i + j], tail[j]) for j in range(size))]
        if hits:
            info.update(grade="full" if size == len(clean) else "suffix",
                        matched=size, candidates=len(hits), ambiguous=len(hits) > 1)
            return hits[0] + size, info
    if len(clean) > 1 and len(clean[-1]) >= 8:
        last = clean[-1]
        hits = [i for i in range(len(norm)) if _same_ocr_line(norm[i], last)]
        if hits:
            info.update(grade="single", matched=1, candidates=len(hits), ambiguous=len(hits) > 1)
            return hits[0] + 1, info
    return None, info


def confirmed_history_boundary(lines,anchor,context,now):
    """A double-read separator before the saved block permits conservative replay."""
    if (not isinstance(context,dict) or context.get("version")!=1 or
            context.get("anchor_hash")!=_anchor_hash(anchor) or not context.get("time")):
        return None
    try:
        stamp=datetime.fromisoformat(context["time"])
    except (TypeError,ValueError):
        return None
    if (stamp.tzinfo is None)!=(now.tzinfo is None) or stamp>now:
        return None
    verified=[(i,t) for i,row in enumerate(lines)
              if getattr(row,"confirmed_time",False) and (t:=day_time(row,now))]
    if any(t>u for (_,t),(_,u) in zip(verified,verified[1:])):
        return None
    for i,t in verified:
        if t<stamp and t>=now-timedelta(days=FRESH_DAYS) and i+1<len(lines):
            return i
    return None


def verified_time_block(lines, anchor, context, now):
    """Reread the whole block, never advance past a fuzzy text match."""
    if (not anchor or not isinstance(context,dict) or context.get("version")!=1
            or not context.get("time") or context.get("anchor_hash")!=_anchor_hash(anchor)):
        return None
    markers=[(i,stamp) for i,row in enumerate(lines) if (stamp:=day_time(row,now))]
    found=[i for i,stamp in markers if stamp.isoformat(timespec="seconds")==context["time"]]
    if len(found)!=1 or any(a>b for (_,a),(_,b) in zip(markers,markers[1:])):
        return None
    i=found[0]
    end=next((j for j,_ in markers if j>i),len(lines))
    block=list(map(normalize,lines[i+1:end]))
    # Two ordered, different supporting rows, one substantial. Never
    # substitute changed numbers or infer a date from the system clock.
    for j,row in enumerate(block):
        if len(row)<8 or len(set(row))<5:
            continue
        for k,ref in enumerate(anchor[:-1]):
            if not _same_ocr_line(row,normalize(ref)):
                continue
            if any(len(other)>=4 and other!=row and _same_ocr_line(other,normalize(tail))
                   for other in block[j+1:j+9] for tail in anchor[k+1:]):
                return i
    return None


def resume_index(lines, anchor, now, diagnostic=None, anchor_context=None):
    # Use the same exclusions as anchor_for, then translate the end position
    # back into the original OCR list so time markers remain available.
    indices = [i for i,t in enumerate(lines) if anchor_for([t], now)]
    visible = [normalize(lines[i]) for i in indices]
    end, info = _anchor_match(visible, anchor)
    # A changed pane width wraps the same message onto different OCR rows.
    # Only a unique complete text span ending exactly on a row boundary
    # qualifies. Retain the existing time/context checks below.
    if info["grade"] != "full" and anchor:
        needle = "".join(map(normalize, anchor))
        if len(needle) >= 24 and len(set(needle)) >= 8:
            stream = "".join(visible)
            pos = stream.find(needle)
            if pos >= 0 and stream.find(needle, pos+1) < 0:
                offset = 0
                for i, line in enumerate(visible):
                    offset += len(line)
                    if offset == pos + len(needle):
                        end = i + 1
                        info = dict(grade="full", matched=len(anchor), candidates=1,
                                    ambiguous=False, rewrapped=True)
                        break
    accepted = False
    if end and info["grade"] == "full":
        # A full match is still a text-only guess.  When 0.8.6 context exists
        # (same anchor hash and a visible time), require the candidate to be
        # at that same visible time; this rejects a later repeated copy.
        # Legacy anchors without context stay compatible.
        if (isinstance(anchor_context, dict)
                and anchor_context.get("anchor_hash") == _anchor_hash(anchor)
                and anchor_context.get("time") is not None):
            original_end = indices[end - 1] + 1
            if _context_confirms(anchor_context, anchor, lines, original_end, now):
                accepted = True
                info["context_verified"] = True
            else:
                if diagnostic is not None:
                    diagnostic["anchor_rejected"] = dict(info)
                end = None
        else:
            accepted = True
    # A clipped final glyph can disappear on the next render. Resume at
    # the preceding unique block, keeping every row beyond it for review.
    if not end and len(anchor) == 5 and len(normalize(anchor[-1])) <= 3:
        prefix = list(map(normalize, anchor[:-1]))
        if len(set(prefix)) >= 3 and sum(map(len, prefix)) >= 24:
            hits = [i for i in range(len(visible)-3) if visible[i:i+4] == prefix]
            if len(hits) == 1:
                end = hits[0] + 4
                accepted = True
                info = {"grade": "short_tail", "matched": 4, "candidates": 1, "ambiguous": False}
                if diagnostic is not None:
                    diagnostic["short_tail"] = True
    if end and not accepted and info["grade"] in ("suffix", "single"):
        # Weaker suffix/single-line hits are only accepted when the stored
        # visible-time context and anchor hash both confirm the same spot.
        original_end = indices[end - 1] + 1
        if _context_confirms(anchor_context, anchor, lines, original_end, now):
            accepted = True
            info["context_verified"] = True
        else:
            if diagnostic is not None:
                diagnostic["anchor_rejected"] = dict(info)
            end = None
    elif end and accepted and diagnostic is not None:
        # A rejected candidate on an earlier page is no longer relevant once a
        # complete anchor is found and the cursor advances from that anchor.
        diagnostic.pop("anchor_rejected", None)
    if diagnostic is not None:
        diagnostic["anchor_match"] = dict(info)
    return indices[end-1]+1 if end and accepted else None


def anchor_index(lines: list[str], anchor: list[str] | None) -> int | None:
    """Permissive helper used by older diagnostics/tests.

    Incremental reads use :func:`resume_index`, which refuses an unconfirmed
    suffix or single-line hit instead of advancing the cursor on a guess.
    """

    if not anchor:
        return None
    return _anchor_match(lines, anchor)[0]


def load_anchor(store, source_id: int) -> list[str]:
    raw = store.get_meta(f"visual_anchor:{source_id}", "[]")
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        return []
    return value


def load_anchor_context(store, source_id: int):
    raw = store.get_meta(f"visual_anchor_context:{source_id}", "")
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) and value.get("version") == 1 else None


class ScreenText(str):
    """Keep layout hints without changing anchor comparison or stored text."""


def screen_lines(lines):
    result = []
    prev = None
    for row in lines:
        if not row.text.strip():
            continue
        text = ScreenText(row.text)
        text.top, text.left = row.top, row.left
        if hasattr(row,"right"):
            text.ocr_box=(row.left,row.top,row.right,row.bottom)
        h = max(10, row.bottom-row.top)
        text.boundary = bool(prev and (row.top-prev.bottom > h*0.95
                            or abs(row.left-prev.left) > 7*h and row.top > prev.bottom
                            or re.match(r"^[^:：\s]{1,12}[:：](?!\d)", text)))
        result.append(text)
        prev = row
    return result


def to_input(
    source: dict,
    lines: list[str],
    start: int,
    now: datetime,
    *,
    previous_time: datetime | None = None,
) -> LoadedInput:
    """Group OCR lines by the nearest visible time marker.

    Content before the first visible marker is deliberately not emitted.
    Using the capture time there could make the model calculate a wrong
    relative deadline (e.g. "tomorrow" from the wrong day).
    """

    envelopes: list[RawEnvelope] = []
    sent: datetime | None = None
    parts: list[str] = []

    def flush() -> None:
        nonlocal sent, parts
        if not parts or sent is None:
            parts = []
            return
        content = "\n".join(parts)
        parts = []
        offset = fingerprint(content + "|" + sent.isoformat())
        record = dict(
            source="wechat",
            account_id=VISUAL_ACCOUNT,
            conversation_type="group",
            conversation_id=source["conversation_id"],
            chat_name=source["conversation_name"],
            sender_name="微信屏幕识别（本地 OCR）",
            ts=sent.timestamp(),
            content=content,
            source_offset=offset,
        )
        envelopes.append(
            RawEnvelope(record=record, event_id=offset, source="wechat", ordinal=len(envelopes))
        )

    for i, line in enumerate(lines):
        marker = day_time(line, now)
        if marker is not None:
            if sent is not None:
                flush()
            sent = marker
        elif i >= start and sent is not None:
            if parts and getattr(line,"boundary",False):
                flush()
            parts.append(line)
    if sent is not None:
        flush()
    return LoadedInput(
        envelopes=envelopes,
        file_format="wechat_visual",
        message_events=len(envelopes),
        ignored_events=0,
        source_hint="wechat",
    )


def _old_cutoff_index(lines: list[str], now: datetime) -> int:
    """Drop whole old day sections only where a visible time marker proves it."""

    cutoff = now - timedelta(days=FRESH_DAYS)
    start = 0
    for i, text in enumerate(lines):
        marker = day_time(text, now)
        if marker is not None and marker < cutoff:
            j = i + 1
            while j < len(lines) and day_time(lines[j], now) is None:
                j += 1
            start = j
    return start


def _history_pages(lines, chunk, views, cache):
    """Align alternate readings by row identity, never text or screen coordinates.

    A merged page can contain rows from different frames. Only OCR the current
    frame and retain the surviving rows of each previous transcription.
    """
    for k, view in enumerate(views):
        if len(view) != len(chunk):
            continue
        mapping = {id(row): text for row, text in cache.get(k, ())}
        for row, text in zip(chunk, view):
            if hasattr(row, "ocr_box"):
                mapping[id(row)] = text
        aligned = [mapping.get(id(row), row) for row in lines]
        cache[k] = [(row, text) for row, text in zip(lines, aligned)
                    if hasattr(row, "ocr_box")]
        yield view if len(lines) == len(chunk) and all(a is b for a, b in zip(lines, chunk)) else aligned


def _wrapped_tail(view, anchor, context, now, marker, stop):
    """Find the complete last message across line breaks within one verified time block."""
    tail = normalize(anchor[-1])
    if len(tail) < 16 or len(set(tail)) < 8:
        return None
    hits = set()
    rows = list(map(normalize, view))
    for j in range(marker + 1, stop):
        for end in range(j + 1, min(stop, j + 4) + 1):
            joined = "".join(rows[j:end])
            if len(joined) != len(tail) or _critical(joined) != _critical(tail):
                continue
            if joined == tail or (sum(a != b for a, b in zip(joined, tail)) <= 2
                                  and any(len(ref) >= 8 and normalize(ref) in rows[marker+1:j]
                                          for ref in anchor[:-1])):
                hits.add(end)
    if len(hits) == 1:
        end = hits.pop()
        if _context_confirms(context, anchor, view, end, now):
            return end
    return None


def _timed_tail(view, anchor, context, now, marker, stop):
    """Verify a short final row with independent evidence across the separator."""
    if len(anchor) < 3 or stop - marker < 3:
        return None
    refs = list(map(normalize, anchor))
    before, tail = refs[-2:]
    if len(before) < 8 or len(tail) < 2 or len(set(before)) < 5:
        return None
    rows = list(map(normalize, view))
    hits = [i for i in range(marker + 2, stop) if rows[i] == tail]
    if len(hits) > 1 and len(refs) == 5 and refs[-3] == tail:
        # Identical replies by different senders require the whole sequence.
        # A clipped sender label is not enough to choose the later reply.
        hits = [j for j in hits if j - 4 > marker and rows[j - 4] == refs[0]
                and rows[j - 2] == tail and len(refs[1]) >= 8
                and _same_ocr_line(rows[j - 3], refs[1])]
    if len(hits) != 1:
        return None
    j = hits[0]
    near = rows[j - 1]
    if (len(near) != len(before) or _critical(near) != _critical(before)
            or sum(a != b for a, b in zip(near, before)) > 2
            or not _context_confirms(context, anchor, view, j + 1, now)):
        return None
    # A timestamp and two short lines can repeat. Also require a distinct
    # unique exact row from the saved prefix, close to this pair.
    if not any(len(ref) >= 8 and ref not in (before, tail) and rows.count(ref) == 1
               and ref in rows[max(0, j - 7):j - 1] for ref in refs[:-2]):
        return None
    return j + 1


def history_consensus(views,anchor,context,now):
    """Only use agreement on one row boundary. Keep primary text for import."""
    results=[]
    for view in views:
        diag={}
        end=resume_index(view,anchor,now,diag,anchor_context=context)
        hit=diag.get("anchor_match",{})
        if (end is None and not context and len(anchor)==5 and len(anchor[0])>=16
                and hit.get("matched")==4 and not hit.get("ambiguous")):
            # A width change can wrap just the first row. Require the whole
            # five-line anchor and the same critical tokens after joining.
            visible=[(i,normalize(t)) for i,t in enumerate(view) if anchor_for([t],now)]
            hits=[]
            for j in range(len(visible)-5):
                block=visible[j:j+6]
                if block[1][0]!=block[0][0]+1:
                    continue
                joined=block[0][1]+block[1][1]
                if (len(joined)==len(normalize(anchor[0])) and _same_ocr_line(joined,normalize(anchor[0]))
                        and all(_same_ocr_line(t,normalize(ref)) for (_,t),ref in zip(block[2:],anchor[1:]))):
                    hits.append(block[-1][0]+1)
            if len(hits)==1:
                end=hits[0]
                hit=dict(grade="full",matched=5,candidates=1,ambiguous=False,rewrapped=True)
        if end is None and isinstance(context,dict) and context.get("time"):
            # A better-looking repeat elsewhere must not hide the actual
            # timestamp. Limit the second lookup to one verified block.
            marks=[(i,t.isoformat(timespec="seconds")) for i,row in enumerate(view)
                   if (t:=day_time(row,now))]
            starts=[i for i,s in marks if s==context["time"]]
            if len(starts)==1:
                i=starts[0]
                stop=next((j for j,_ in marks if j>i),len(view))
                block={}
                boundary=resume_index(view[i:stop],anchor,now,block,anchor_context=context)
                candidate=block.get("anchor_match",{})
                if (boundary and candidate.get("context_verified") and candidate["matched"]>=2
                        and sum(len(normalize(t)) for t in anchor[-candidate["matched"]:])>=12):
                    end,hit=i+boundary,candidate
                elif not boundary and not candidate.get("ambiguous"):
                    end = _timed_tail(view, anchor, context, now, i, stop)
                    if end is not None:
                        hit = dict(grade="suffix", matched=2, candidates=1, ambiguous=False,
                                   context_verified=True, prefix_verified=True)
                    else:
                        end = _wrapped_tail(view, anchor, context, now, i, stop)
                        if end is not None:
                            hit = dict(grade="single", matched=1, candidates=1, ambiguous=False,
                                       context_verified=True, rewrapped=True)
        if end is None:
            continue
        if (hit.get("ambiguous") or
                not (hit.get("grade")=="full" or hit.get("context_verified"))):
            return None
        results.append((end,hit))
    if len(results)<2 or len({x[0] for x in results})!=1:
        return None
    return min(results,key=lambda pair:pair[1]["matched"])


def read_group(
    screen, source, anchor, now, *, progress=None, report=None,
    anchor_context=None, checkpoint=None, save_checkpoint=None
):
    """Keep retries independent. Never resume a checkpoint after a reflow."""
    try:
        return _read_attempt(screen,source,anchor,now,progress=progress,report=report,
                             anchor_context=anchor_context,checkpoint=checkpoint,
                             save_checkpoint=save_checkpoint)
    except VisualError as exc:
        retry=getattr(screen,"retry_viewport",None)
        if (exc.code not in {"visual_page_gap","visual_bottom","visual_anchor_missing"}
                or not callable(retry) or not retry()):
            raise
        if report is not None:
            report.clear()
            report["retry_reason"]=exc.code
        if progress:
            progress("窗口已调整，正在重新核对群聊并从底部读取")
    return _read_attempt(screen,source,anchor,now,progress=progress,report=report,
                         anchor_context=anchor_context,save_checkpoint=save_checkpoint)


def _read_attempt(
    screen, source, anchor: list[str] | None, now: datetime, *, progress=None, report=None,
    anchor_context=None, checkpoint=None, save_checkpoint=None
) -> tuple:
    """Scroll a whitelist group from bottom up to its previous anchor.

    Returns ``(LoadedInput, new_anchor, warning)``.  Raises ``VisualError`` if
    the page stream cannot be proven continuous or an existing anchor is not
    found.  In all cases the page is asked to return to the bottom when safe.
    """

    name = source["conversation_name"]
    had_anchor = bool(anchor)
    if anchor:
        # Heal old anchors: drop timestamps and transient UI text before use.
        anchor = anchor_for(anchor, now)
    import time
    deadline = min(time.monotonic()+120,getattr(screen,"cycle_deadline",float("inf")))
    diagnostic={"page":0,"stage":"打开群聊","sizes":[]}
    if report is not None:
        report["diagnostic"]=diagnostic
    screen.open_group(name)
    lines: list[str] = []
    previous_chunk: list[str] | None = None
    warnings: list[str] = ["上次定位信息不足，按最近 7 天补读"] if had_anchor and not anchor else []
    start: int | None = 0 if not anchor else None
    seeking_time = False
    first_chunk = None
    page_start = 0
    if report is not None:
        report["checkpoint"] = "none"
    if checkpoint:
        valid = False
        try:
            saved_page = int(checkpoint["page"])
            saved_anchor = checkpoint["anchor"]
            saved_lines = list(checkpoint["lines"])
            saved_prev = list(checkpoint["previous_chunk"])
            saved_first = list(checkpoint["first_chunk"])
            saved_warnings = list(checkpoint["warnings"])
            saved_diag = dict(checkpoint["diagnostic"])
            saved_start = checkpoint.get("start")
            saved_seeking = bool(checkpoint.get("seeking_time"))
            valid = saved_page >= 0 and saved_anchor == anchor
        except (KeyError, TypeError, ValueError):
            valid = False
        if valid:
            fresh = screen.latest(name) if hasattr(screen, "latest") else screen.page(name)
            valid = checkpoint_page_same(fresh, saved_first)
            if valid:
                for _ in range(saved_page):
                    screen.older()
                valid = checkpoint_page_same(screen.page(name), saved_prev)
                if valid:
                    # The snapshot is taken just before the original loop's
                    # upward scroll.  Reproduce that one scroll before
                    # fetching the next page.
                    screen.older()
        if valid:
            lines = saved_lines
            previous_chunk = saved_prev
            start = saved_start
            seeking_time = saved_seeking
            warnings = saved_warnings
            diagnostic.clear()
            diagnostic.update(saved_diag)
            diagnostic["resumed"] = True
            diagnostic["page"] = saved_page + 1
            first_chunk = saved_first
            page_start = saved_page + 1
            if report is not None:
                report["checkpoint"] = "resumed"
        else:
            if report is not None:
                report["checkpoint"] = "discarded"
            # We just scrolled back while validating; return to the bottom
            # before the normal page-0 latest() lane.
            screen.bottom_if_safe()
            if hasattr(screen, "_distance"):
                screen._distance = 0

    def notify(text: str) -> None:
        if progress is not None:
            progress(text)

    history_cache = {}
    try:
        limit = getattr(screen, "max_pages", MAX_PAGES) if anchor else MAX_PAGES
        for page in range(page_start, limit):
            if time.monotonic() > deadline:
                raise VisualError("单群读取超时，保留原进度", "visual_timeout")
            notify(f"  ↳ 正在读取「{name}」第 {page + 1} 屏…")
            diagnostic.update(stage="识别正文",page=page+1)
            if page == 0 and hasattr(screen, "latest"):
                diagnostic["stage"] = "确认最新位置"
                chunk = screen.latest(name)
            else:
                chunk = screen.page(name)
            diagnostic["sizes"].append(len(chunk))
            if chunk:
                notify(f"  ↳ 已读取「{name}」第 {page + 1} 屏（{len(chunk)} 行）")
            if not chunk:
                if seeking_time:
                    break
                if anchor:
                    raise VisualError(
                        "未找到上次的位置，可能已到顶部或 OCR 变化，本轮不保存进度",
                        "visual_anchor_missing",
                    )
                if not lines:
                    raise VisualError("当前屏没有可识别正文，请确认微信已加载消息和 OCR 语言包", "visual_empty")
                raise VisualError("翻页时没有识别到文字，可能已到顶部或页面被遮挡", "visual_page_gap")
            if page == 0:
                lines = list(chunk)
                first_chunk = list(chunk)
            else:
                if previous_chunk is not None and same_page(list(chunk), previous_chunk):
                    if time.monotonic() < deadline:
                        # One missed wheel event must not be mistaken for the
                        # top.  The same ambiguity exists on a first read (no
                        # anchor) -- otherwise a single lost wheel event makes
                        # the current page the new anchor and permanently
                        # skips older visible history.  Retry once either way.
                        if anchor and start is None:
                            diagnostic.setdefault("stalls", []).append(page+1)
                        else:
                            diagnostic.setdefault("top_checks", []).append(page+1)
                        screen.older()
                        chunk = screen.page(name)
                        diagnostic["sizes"].append(len(chunk))
                    if not chunk or same_page(list(chunk), previous_chunk):
                        break
                window = len(previous_chunk)
                for attempt in range(3):
                    layout = layout_join(list(chunk), previous_chunk, lines, now)
                    if layout is not None:
                        merged, joined = layout, True
                        diagnostic.setdefault("layout", []).append(page+1)
                        break
                    merge_evidence = {}
                    merged, joined = merge_page(list(chunk), lines[:window], min_overlap=2,
                                                now=now, evidence=merge_evidence)
                    if joined:
                        merged.extend(lines[window:])
                        if attempt and (merged == lines or same_page(chunk, previous_chunk)):
                            joined = False
                        if joined:
                            diagnostic.setdefault("merge", []).append(
                                {"page": page + 1, **merge_evidence})
                        break
                    register = getattr(screen, "registered_join", None)
                    if callable(register):
                        cut = register(chunk, previous_chunk, lines)
                        if cut is not None and cut != lines:
                            merged, joined = cut, True
                            diagnostic.setdefault("registered", []).append(page+1)
                            break
                    pixel_check = getattr(screen, "pixel_overlap", None)
                    if (callable(pixel_check) and lines and previous_chunk and lines[0] == previous_chunk[0]
                            and pixel_check(chunk, previous_chunk)):
                        merged, joined = list(chunk[:-1]) + lines, True
                        diagnostic.setdefault("pixel_overlap", []).append(page+1)
                        break
                    if attempt == 2 or not hasattr(screen, "bridge") or time.monotonic() >= deadline:
                        break
                    diagnostic["stage"] = "回滚补读"
                    diagnostic.setdefault("retries", []).append(page+1)
                    screen.bridge()
                    chunk = screen.page(name)
                    diagnostic["sizes"].append(len(chunk))
                if not joined:
                    diagnostic.update(stage="拼接翻页",prior=len(lines),shared=len(set(map(normalize,chunk))&set(map(normalize,previous_chunk or []))))
                    if seeking_time:
                        # Never bridge an uncertain join. Keep the original
                        # verified span and retain its untimed clues locally.
                        break
                    dumper = getattr(screen, "dump_page_debug", None)
                    if callable(dumper):
                        try:
                            dumper()
                        except Exception:
                            pass
                    raise VisualError(
                        f"翻页文字未能与上一屏衔接（第 {page + 1} 屏），为避免遗漏本轮不保存进度",
                        "visual_page_gap",
                    )
                if merged == lines:
                    # A scroll did not move; for an existing anchor this is a
                    # failed search, not a successful end of history.
                    break
                if seeking_time:
                    # Additional context must preserve the entire anchored
                    # page exactly. Only its preceding time marker is used.
                    if merged[-len(lines):] == lines:
                        start += len(merged) - len(lines)
                        lines = merged
                    break
                lines = merged
            if anchor:
                diagnostic["stage"] = "定位上次进度"
                diagnostic["matches"] = len(set(map(normalize,lines)) & set(map(normalize,anchor)))
                start = resume_index(lines, anchor, now, diagnostic, anchor_context=anchor_context)
                if start is None and callable(getattr(screen,"history_views",None)):
                    views = _history_pages(lines, chunk, screen.history_views(chunk, now), history_cache)
                    result = history_consensus(views, anchor, anchor_context, now)
                    if result:
                        start,diagnostic["anchor_match"]=result
                        diagnostic["history_recheck"]=True
                        diagnostic.pop("anchor_rejected",None)
                if start is None and hasattr(screen,"registered_join"):
                    start=verified_time_block(lines,anchor,anchor_context,now)
                    if start is not None:
                        diagnostic["time_block"]=True
                        warnings.append("已核对历史时间与相邻文字，从该时间段开头补读")
                        break
                    start=confirmed_history_boundary(lines,anchor,anchor_context,now)
                    if start is not None:
                        diagnostic["earlier_time"]=True
                        warnings.append("文字未完全匹配，已从上次记录之前的可见时间补读")
                        break
                if start is not None:
                    # A fast-moving conversation may start the page mid-block.
                    # In this same foreground pass look back one screen at most.
                    if (start >= len(lines) or page + 1 == limit or
                            any(day_time(line, now) for line in lines[:start + 1])):
                        break
                    seeking_time = True
                elif _old_cutoff_index(lines, now):
                    break
                elif page == limit - 1:
                    raise VisualError("未在翻页上限内找到上次的位置，可能 OCR 变化或有遗漏，本轮不保存进度", "visual_anchor_missing")
            else:
                start = _old_cutoff_index(lines, now)
                if any(
                    (marker := day_time(line, now)) is not None and marker < now - timedelta(days=FRESH_DAYS)
                    for line in lines
                ):
                    break
                if page == limit - 1:
                    warnings.append("已到本次翻页上限，仅采集最近若干屏")
                    break
            if save_checkpoint is not None:
                save_checkpoint({
                    "page": page, "anchor": anchor, "lines": list(lines),
                    "previous_chunk": list(chunk), "first_chunk": list(first_chunk or chunk),
                    "start": start, "seeking_time": seeking_time,
                    "warnings": list(warnings), "diagnostic": dict(diagnostic),
                })
            if callable(getattr(screen, "remember_pane", None)):
                screen.remember_pane(chunk)
            previous_chunk = list(chunk)
            screen.older()
        if anchor and start is None:
            # Only a proven time boundary justifies replacing a missing cursor.
            start = _old_cutoff_index(lines, now)
            if not start:
                raise VisualError("翻页停滞且未确认旧位置，保留原进度", "visual_anchor_missing")
            warnings.append("未找到上次的位置，已按最近 7 天重新读取")
            diagnostic["time_fallback"] = True
    finally:
        try:
            screen.bottom_if_safe()
        except Interrupted:
            diagnostic["stage"] = "群聊收尾"
            raise
    from .coverage import inspect_lines
    coverage = inspect_lines(lines, start or 0, now)
    if report is not None:
        report.update(coverage)
        report["pages"] = page + 1
    if anchor and start and resume_index(lines[start:], anchor, now) is not None:
        warnings.append("定位文字重复，已从较早位置补读，保留原进度")
        new_anchor = anchor
    else:
        new_anchor = anchor_for(lines, now)
    if not new_anchor:
        warnings.append("缺少可靠定位文字，下次将重新读取")
    loaded = to_input(source, lines, start or 0, now)
    # A trailing time marker cannot date the text before it. Do this before
    # building the receipt so it includes the warning and the original context.
    if not loaded.envelopes and coverage["missing"]:
        new_anchor = anchor or []
        new_context = anchor_context
        warnings.append("已识别文字但缺少发送时间，本轮保留原定位，请核对后补读")
    elif new_anchor == anchor and anchor:
        new_context = anchor_context
    else:
        new_context = anchor_context_for(lines, new_anchor, now, end=len(lines))
    if report is not None:
        matched = diagnostic.get("anchor_match") or {}
        report["anchor_context"] = new_context
        report["receipt"] = {
            "version": 1,
            "pages": page + 1,
            "lines_seen": len(lines),
            "start_index": int(start or 0),
            "captured": len(loaded.envelopes),
            "missing": report.get("missing", 0),
            "clues": len(report.get("clues", [])),
            "anchor_grade": ("first" if not anchor else matched.get("grade", "none")),
            "history_recheck": bool(diagnostic.get("history_recheck")),
            "resume_mode": ("first" if not anchor else "seven_days" if diagnostic.get("time_fallback")
                            else "time_block" if diagnostic.get("time_block")
                            else "earlier_time" if diagnostic.get("earlier_time") else "anchor"),
            "anchor_matched_lines": matched.get("matched", 0),
            "anchor_candidates": matched.get("candidates", 0),
            "anchor_ambiguous": bool(matched.get("ambiguous")),
            "layout_pages": len(diagnostic.get("layout", [])),
            "merge_pages": len(diagnostic.get("merge", [])),
            "bridges": len(diagnostic.get("retries", [])),
            "stalled_checks": len(diagnostic.get("stalls", [])) + len(diagnostic.get("top_checks", [])),
            "warnings": len(warnings),
            "resumed": bool(diagnostic.get("resumed")),
            "confidence": ("review" if (report.get("missing") or report.get("clues")
                                         or warnings or diagnostic.get("anchor_rejected"))
                           else "high"),
        }
    return loaded, new_anchor, "，".join(dict.fromkeys(warnings))
