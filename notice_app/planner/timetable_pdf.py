"""Read undergraduate timetable PDFs.

The public teaching-affairs export is a single-page weekly grid.  Its columns
are weekdays and its rows are periods; a busy cell contains a course title,
one or more (weeks, periods, room, teacher) offerings, and then a smaller-font
list of classes that must not be treated as courses or venues.

Everything here is local and read-only.  The browser sends a PDF to a preview
endpoint, can adjust/replace rules in the planner, and nothing is written to
the formal store.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import logging
import re
import unicodedata
from typing import Any


class TimetablePdfError(ValueError):
    """A PDF cannot be accepted or is not a recognised 示例大学 timetable."""


# 示例大学 main-campus (Lingshui) undergraduate bell times, used as an editable
# default because the exported PDF only prints period numbers, never clocks.
# The preview returns this list and the UI explicitly asks the user to check it.
DEFAULT_BELL_SCHEDULE = [
    {"period": 1, "start": "08:00", "end": "08:45"},
    {"period": 2, "start": "08:50", "end": "09:35"},
    {"period": 3, "start": "10:05", "end": "10:50"},
    {"period": 4, "start": "10:55", "end": "11:40"},
    {"period": 5, "start": "13:30", "end": "14:15"},
    {"period": 6, "start": "14:20", "end": "15:05"},
    {"period": 7, "start": "15:35", "end": "16:20"},
    {"period": 8, "start": "16:25", "end": "17:10"},
    {"period": 9, "start": "18:00", "end": "18:45"},
    {"period": 10, "start": "18:50", "end": "19:35"},
    {"period": 11, "start": "19:45", "end": "20:30"},
    {"period": 12, "start": "20:35", "end": "21:20"},
]

_WEEKDAYS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
_WEEKDAY_NAMES = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}
_RADICAL_FIX = {"⻢": "马"}
MAX_PDF_BYTES = 5 * 1024 * 1024
MAX_BASE64_CHARS = 8 * 1024 * 1024


def _norm(text: Any) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    for old, new in _RADICAL_FIX.items():
        value = value.replace(old, new)
    return re.sub(r"\s+", " ", value).strip()


def _compact(text: Any) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


def _bell() -> dict[int, dict[str, Any]]:
    return {int(item["period"]): item for item in DEFAULT_BELL_SCHEDULE}


def _offering_start(text: str) -> bool:
    """True for a line that starts a (weeks) (periods) offering."""
    return bool(re.match(r"^\(.*?周.*?\)\s*\(.*?节.*?\)", text))


def _offering_complete(text: str) -> bool:
    if text.count("(") != text.count(")") or not text.endswith(")"):
        return False
    return bool(re.search(r"\(\d+\s*(?:[-~～–—至]\s*\d+)?\s*节\)", text))


def _parse_weeks(source: str) -> list[int]:
    """Turn the compact week notation into an exact sorted list.

    Examples: ``1~16周`` -> 1..16; ``10~12(双),13~17周`` -> even
    weeks in 10..12 plus 13..17; ``7,14周`` -> 7 and 14.
    """
    text = _norm(source)
    text = re.sub(r"周", "", text).strip()
    # A leading 第 is possible in other exports and harmless to accept.
    text = re.sub(r"^第", "", text)
    weeks: set[int] = set()
    for part in re.split(r"[,，;；、]", text):
        token = _norm(part)
        if not token:
            continue
        parity = None
        if "双" in token or "偶" in token:
            parity = 0
        elif "单" in token or "奇" in token:
            parity = 1
        token = re.sub(r"[()双单偶奇周]", "", token).strip()
        numbers = [int(value) for value in re.findall(r"\d+", token)]
        if not numbers:
            raise ValueError(f"周次写法未识别：{part}")
        if len(numbers) == 1:
            low = high = numbers[0]
        elif len(numbers) == 2:
            low, high = numbers
        else:
            raise ValueError(f"周次写法未识别：{part}")
        if low < 1 or high > 60 or low > high:
            raise ValueError(f"周次超出 1–60：{part}")
        for week in range(low, high + 1):
            if parity is not None and week % 2 != parity:
                continue
            weeks.add(week)
    if not weeks:
        raise ValueError("周次为空")
    return sorted(weeks)


def _format_weeks(weeks: list[int]) -> str:
    if not weeks:
        return "无"
    runs: list[str] = []
    start = previous = weeks[0]
    for week in weeks[1:]:
        if week == previous + 1:
            previous = week
            continue
        runs.append(str(start) if start == previous else f"{start}–{previous}")
        start = previous = week
    runs.append(str(start) if start == previous else f"{start}–{previous}")
    return "、".join(runs) + "周"


def _parse_offering(text: str) -> dict[str, Any] | None:
    """Parse one complete offering block (title is handled separately)."""
    value = _norm(text)
    match = re.match(
        r"^\((?P<weeks>.+?周)\)\s*\((?P<first>\d+)\s*"
        r"(?:[-~～–—至]\s*(?P<last>\d+))?\s*节\)\s*(?P<rest>.+)$",
        value,
    )
    if not match:
        return None
    weeks = _parse_weeks(match.group("weeks"))
    first = int(match.group("first"))
    last = int(match.group("last") or first)
    if first < 1 or last > 12 or first > last:
        raise ValueError(f"节次超出 1–12：{first}-{last}")
    rest = _norm(match.group("rest"))
    teacher_match = re.search(
        r"(?P<name>[^\s()]+)\s*\((?P<title>[^()]+)\)\s*$", rest
    )
    if teacher_match:
        location = rest[: teacher_match.start()].strip()
        teacher = teacher_match.group("name").strip()
        teacher_title = teacher_match.group("title").strip()
    else:
        location = rest
        teacher = ""
        teacher_title = ""
    # A line break inside a cell can drop the visual space between a
    # building name and its room code.  Restore it for readable previews.
    location = re.sub(r"(?<=号楼)(?=\S)", " ", _norm(location))
    location = re.sub(r"(?<=馆)(?=(?:建|综|机)\d|[0-9A-Za-z])", " ", location)
    return {
        "weeks": weeks,
        "week_source": _norm(match.group("weeks")),
        "period_start": first,
        "period_end": last,
        "location": location,
        "teacher": teacher,
        "teacher_title": teacher_title,
    }


def _blocks_from_lines(lines: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
    """Rebuild wrapped course blocks using each block's own base font size.

    Course titles/offers share a size; the class roster under a block is 1pt
    smaller.  Different courses in the same column may use different sizes,
    so a global size threshold would drop valid courses.
    """
    groups: list[tuple[str, list[str]]] = []
    title: str | None = None
    base_size = 0.0
    roster_size: float | None = None
    offerings: list[str] = []
    pending: str | None = None

    def finish_offering() -> None:
        nonlocal pending
        if pending is not None:
            offerings.append(pending)
            pending = None

    def finish_group() -> None:
        nonlocal title, offerings
        finish_offering()
        if title is not None:
            groups.append((title, offerings))
        offerings = []

    def same_size(value: float, reference: float) -> bool:
        return abs(value - reference) <= 0.25

    for item in lines:
        text = _norm(item.get("text") or "")
        if not text:
            continue
        size = float(item.get("size") or 0)
        starts = _offering_start(text)
        left_roster = False
        if roster_size is not None:
            # The tiny class list is one size smaller and never part of a
            # course.  Keep skipping its lines until the size changes.
            if not starts and same_size(size, roster_size):
                continue
            roster_size = None
            left_roster = True
        if pending is not None:
            if starts:
                finish_offering()
                pending = text
            elif same_size(size, base_size):
                pending += text
            else:
                # Defensive fallback: do not swallow a roster line into a
                # half-built offering; try to finish the offering as-is.
                finish_offering()
                roster_size = size
                continue
            if pending is not None and _offering_complete(pending):
                finish_offering()
            continue
        if starts:
            pending = text
            if _offering_complete(pending):
                finish_offering()
            continue
        if title is None:
            title = text
            base_size = size
            continue
        if not left_roster and size < base_size and not same_size(size, base_size):
            # After the last offer, smaller text is the class-roster block.
            roster_size = size
            continue
        # Titles in this export fit on one line.  A new non-offer line at the
        # course font size starts the next course block.
        if title is not None:
            finish_group()
        title = text
        base_size = size
    finish_group()
    return groups


def _day_lines(crop: Any) -> list[dict[str, Any]]:
    """Return each extracted line with its median font size (chars unchanged)."""
    lines: list[dict[str, Any]] = []
    for line in crop.extract_text_lines(return_chars=True):
        line_chars = line.get("chars") or []
        if not line_chars:
            continue
        sizes = sorted(float(char.get("size") or 0) for char in line_chars)
        text = _norm(line.get("text") or "")
        if not text:
            continue
        lines.append({"text": text, "size": sizes[len(sizes) // 2]})
    return lines


def _read_meta(page_text: str) -> dict[str, Any]:
    flat = _compact(page_text)
    term_match = re.search(
        r"示例大学学生课表\((20\d{2})-(20\d{2})学年第([一二三四五六七八九十0-9]+)学期\)",
        flat,
    )
    academic_year = ""
    semester = ""
    title = ""
    if term_match:
        academic_year = f"{term_match.group(1)}-{term_match.group(2)}"
        semester = f"第{term_match.group(3)}学期"
        title = f"{academic_year}学年{semester}"

    def field(label: str, stop: str) -> str:
        found = re.search(label + r"[:：](.+?)" + stop + r"[:：]", flat)
        return _norm(found.group(1)) if found else ""

    return {
        "title": title,
        "academic_year": academic_year,
        "semester": semester,
        "grade": field("年级", "学院"),
        "college": field("学院", "专业"),
        "major": field("专业", "班级"),
        "class_name": field("班级", "学号"),
    }


def _hash_rule(weekday: int, first: int, last: int, title: str, location: str) -> str:
    key = f"{weekday}|{first}|{last}|{title}|{location}".encode("utf-8")
    return "pdf-" + hashlib.sha1(key).hexdigest()[:12]


def parse_timetable_pdf(data: bytes, *, filename: str = "") -> dict[str, Any]:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 5:
        raise TimetablePdfError("PDF 文件为空或过小")
    if len(data) > MAX_PDF_BYTES:
        raise TimetablePdfError("PDF 超过 5MB 上限，请压缩后再试")
    if not bytes(data).lstrip().startswith(b"%PDF-"):
        raise TimetablePdfError("不是有效的 PDF 文件（缺少 PDF 文件头）")
    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover - deployment dependency guard
        raise TimetablePdfError("服务器缺少 PDF 解析组件 pdfplumber，请先安装 requirements.txt") from exc
    logging.getLogger("pdfminer").setLevel(logging.ERROR)

    warnings: list[str] = []
    all_offerings: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}
    tables_seen = 0
    try:
        with pdfplumber.open(io.BytesIO(bytes(data))) as pdf:
            pages = len(pdf.pages)
            if pages == 0:
                raise TimetablePdfError("PDF 中没有页面")
            for page_index, page in enumerate(pdf.pages, 1):
                if page_index == 1:
                    meta = _read_meta(page.extract_text() or "")
                tables = page.find_tables()
                if not tables:
                    warnings.append(f"第 {page_index} 页没有识别到课表网格")
                    continue
                for table in tables:
                    data_rows = table.extract()
                    if not data_rows or len(data_rows) <= 1:
                        continue
                    header = [_compact(cell or "") for cell in data_rows[0]]
                    weekday_columns: dict[int, int] = {}
                    for column, label in enumerate(header):
                        match = re.search(r"星期([一二三四五六日天])", label)
                        if match and match.group(1) in _WEEKDAYS:
                            weekday_columns[column] = _WEEKDAYS[match.group(1)]
                    if len(weekday_columns) < 5:
                        continue
                    tables_seen += 1
                    header_bottom = table.rows[0].bbox[3]
                    bottom = table.bbox[3]
                    for column, weekday in weekday_columns.items():
                        header_cells = table.rows[0].cells
                        bounds = header_cells[column]
                        if not bounds:
                            continue
                        x0, x1 = bounds[0], bounds[2]
                        crop = page.crop((x0, header_bottom, x1, bottom))
                        lines = _day_lines(crop)
                        for title, offerings in _blocks_from_lines(lines):
                            for raw_offering in offerings:
                                try:
                                    parsed = _parse_offering(raw_offering)
                                except ValueError as exc:
                                    warnings.append(f"{_WEEKDAY_NAMES[weekday]}「{title}」：{exc}")
                                    parsed = None
                                if not parsed:
                                    warnings.append(f"{_WEEKDAY_NAMES[weekday]}「{title}」有一条安排未识别")
                                    continue
                                parsed.update({
                                    "title": title,
                                    "weekday": weekday,
                                    "page": page_index,
                                })
                                all_offerings.append(parsed)
    except TimetablePdfError:
        raise
    except Exception as exc:
        raise TimetablePdfError(f"PDF 解析失败：{type(exc).__name__}") from exc

    if not tables_seen:
        raise TimetablePdfError("未识别到课表网格；请确认文件是示例大学教务系统下载的学生课表 PDF")
    if not all_offerings:
        raise TimetablePdfError("找到课表网格，但没有识别到任何课程安排")

    bell = _bell()
    grouped: dict[tuple[int, int, int, str, str], dict[str, Any]] = {}
    for item in all_offerings:
        first = int(item["period_start"])
        last = int(item["period_end"])
        if first not in bell or last not in bell:
            warnings.append(f"{_WEEKDAY_NAMES[int(item['weekday'])]}「{item['title']}」节次不在默认范围内，未加入")
            continue
        location = item["location"]
        # Wrapped lines sometimes lose the space between building and room;
        # ignore whitespace for grouping so the same venue merges cleanly.
        location_key = re.sub(r"\s+", "", location)
        key = (int(item["weekday"]), first, last, item["title"], location_key)
        group = grouped.get(key)
        if group is None:
            group = {
                "weekday": int(item["weekday"]),
                "period_start": first,
                "period_end": last,
                "title": item["title"],
                "location": location,
                "weeks": set(),
                "week_sources": [],
                "teachers": [],
            }
            grouped[key] = group
        group["weeks"].update(int(week) for week in item["weeks"])
        week_source = str(item.get("week_source") or "").strip()
        if week_source and week_source not in group["week_sources"]:
            group["week_sources"].append(week_source)
        teacher = str(item.get("teacher") or "").strip()
        teacher_title = str(item.get("teacher_title") or "").strip()
        teacher_label = teacher + (f"（{teacher_title}）" if teacher_title else "")
        if teacher_label and teacher_label not in group["teachers"]:
            group["teachers"].append(teacher_label)

    rules: list[dict[str, Any]] = []
    for key in sorted(
        grouped,
        key=lambda value: (value[0], value[1], value[2], value[4], value[3]),
    ):
        group = grouped[key]
        weeks = sorted(group["weeks"])
        weekday = int(group["weekday"])
        first = int(group["period_start"])
        last = int(group["period_end"])
        start = bell[first]["start"]
        end = bell[last]["end"]
        title = group["title"]
        location = group["location"]
        rules.append({
            "id": _hash_rule(weekday, first, last, title, location),
            "title": title,
            "weekday": weekday,
            "weekday_label": _WEEKDAY_NAMES[weekday],
            "start": start,
            "end": end,
            "weeks": "all",
            "week_list": weeks,
            "week_text": _format_weeks(weeks),
            "week_sources": group["week_sources"],
            "period_start": first,
            "period_end": last,
            "period_label": f"{first}-{last}节" if first != last else f"{first}节",
            "skip_exam_weeks": False,
            "location": location,
            "teachers": group["teachers"],
            "resources": [],
            "source": "pdf",
        })
    rules.sort(key=lambda item: (item["weekday"], item["start"], item["end"], item["title"], item["location"]))

    return {
        "ok": True,
        "source": "dlut-undergrad-pdf",
        "filename": filename,
        "title": meta.get("title", ""),
        "term": {
            "title": meta.get("title", ""),
            "academic_year": meta.get("academic_year", ""),
            "semester": meta.get("semester", ""),
            "grade": meta.get("grade", ""),
            "college": meta.get("college", ""),
            "major": meta.get("major", ""),
            "class_name": meta.get("class_name", ""),
        },
        "counts": {
            "pages": pages,
            "tables": tables_seen,
            "offerings": len(all_offerings),
            "rules": len(rules),
            "warnings": len(warnings),
        },
        "weekly_classes": rules,
        "warnings": warnings,
        "bell_schedule": DEFAULT_BELL_SCHEDULE,
        "bell_note": "PDF 只提供节次，不提供钟点；以上为默认默认本科作息，请在导入预览中核对后再加入。",
    }


def parse_timetable_upload(payload: dict[str, Any]) -> dict[str, Any]:
    """Decode the JSON upload from the browser and parse it in memory only."""
    if not isinstance(payload, dict):
        raise TimetablePdfError("请求体必须是 JSON 对象")
    raw = payload.get("data")
    if not isinstance(raw, str) or not raw.strip():
        raise TimetablePdfError("缺少 PDF 文件内容")
    if raw.startswith("data:"):
        try:
            raw = raw.split(",", 1)[1]
        except IndexError as exc:
            raise TimetablePdfError("PDF 数据格式不正确") from exc
    if len(raw) > MAX_BASE64_CHARS:
        raise TimetablePdfError("PDF 上传内容过大")
    try:
        data = base64.b64decode(re.sub(r"\s+", "", raw), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise TimetablePdfError("PDF 的 base64 内容不合法") from exc
    filename = str(payload.get("filename") or "课表.pdf").replace("\\", "/").split("/")[-1][:180]
    return parse_timetable_pdf(data, filename=filename)
