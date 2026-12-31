"""Local OCR coverage. Only timed messages enter extraction. No screen access."""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

from .visual import day_time, fingerprint, normalize

KEYWORDS = re.compile(r"截止|提交|报名|务必|通知|填写|收集|上交|交表|全体|名单|@所有人|更正|改为|提前|取消|延期|会议|参加|考试|集合|签到|接龙|请于")
MEDIA = re.compile(r"[\[【](?:图片|文件|语音|视频|附件|动画表情)[\]】]|见(?:下图|附件|上图)|如图所示|详见文件|\.(?:docx?|xlsx?|pptx?|pdf|zip|rar|png|jpe?g)(?:$|[^\w])", re.I)


def inspect_lines(lines, start, now):
    timed = False
    missing = set()
    clues = {}
    for index, text in enumerate(lines):
        if day_time(text, now) is not None:
            timed = True
            continue
        if index < start or not text.strip():
            continue
        norm = normalize(text)
        if norm in {"跳转到最新消息", "回到最新消息", "以下为新消息", "以下是新消息", "查看更多消息", "没有更多消息"}:
            continue
        if not timed:
            missing.add(fingerprint(norm))
        if MEDIA.search(norm):
            kind = "疑似图片或附件"
        elif not timed and KEYWORDS.search(norm):
            kind = "缺少发送时间"
        else:
            continue
        key = fingerprint(kind + norm)
        clues[key] = {"id": key, "kind": kind, "text": text[:320],
                      "seen_at": now.isoformat(timespec="seconds")}
        if not timed:
            clues[key]["missing_id"] = fingerprint(norm)
    return {"missing": len(missing), "missing_ids": sorted(missing), "clues": list(clues.values())}


def select_recheck(envelopes, old, report):
    """Avoid sending every paragraph with a generic image/file placeholder."""
    targets = {c["id"]: normalize(c["text"]) for c in old.get("clues", [])}
    targets = {k: v for k, v in targets.items() if v and not MEDIA.fullmatch(v)}
    matched = set()
    recovered = set()
    missing_ids = set(old.get("missing_ids", []))
    picked = []
    for env in envelopes:
        lines = [normalize(line) for line in env.record["content"].splitlines()]
        recovered.update(missing_ids.intersection(fingerprint(line) for line in lines))
        hits = {cid for cid, target in targets.items() if any(
            line == target or (len(target) >= 6 and (target in line or
                SequenceMatcher(None, target, line, autojunk=False).ratio() >= 0.85))
            for line in lines)}
        if hits:
            picked.append(env)
            matched.update(hits)
    report["matched_ids"] = sorted(matched)
    report["recovered_ids"] = sorted(recovered)
    report["rechecked_segments"] = len(picked)
    return picked


def load(store, source_id):
    raw = store.get_meta(f"visual_coverage:{source_id}")
    return json.loads(raw) if raw else {}


def row(store, source):
    info = load(store, source["id"])
    state = source.get("state") or {}
    status = info.get("status", "unknown")
    reason = info.get("warning", "")
    if status == "ok" and info.get("lag"):
        status,reason = "partial","仅恢复旧记录，之后的消息尚未采集"
    if status == "unread":
        reason = "本轮尚未完成读取或已中断"
    elif state.get("status") == "error":
        status, reason = "failed", state.get("error_message") or "读取失败"
    elif status == "ok" and (info.get("clues") or reason or info.get("missing")):
        status = "partial"
    # Acknowledge only the precise set of gaps displayed by this browser.
    gap_token = gap_key(info) if not info.get("lag") and status == "partial" and (info.get("missing") or info.get("warning")) else None
    public = {k:info[k] for k in ("missing","pages","rechecked_segments","failures","lag","captured_at","message_at","receipt") if k in info}
    return {**public, "attempt":state.get("last_attempt_at"), "gap_token": gap_token, "id": source["id"], "name": source["conversation_name"],
            "status": status, "reason": reason, "error_code": state.get("error_code"),
            "analysis_pending": bool(store.get_meta(f"capture:{source['id']}")),
            "last_success_at": state.get("last_success_at"),
            "clues": info.get("clues", [])}


def gap_key(info):
    return "gap_" + fingerprint(json.dumps([info.get(k) for k in ("missing_ids", "missing", "warning", "checked_at")]))


def acknowledge(store, sid, clue_id):
    with store._lock, store.conn:
        info = load(store, sid)
        if not info:
            return False
        if clue_id == gap_key(info):
            if not (info.get("missing") or info.get("warning")):
                return False
            info.update(missing=0, missing_ids=[], warning="")
        else:
            old = info.get("clues", [])
            clue = next((c for c in old if c["id"] == clue_id), None)
            if not clue:
                return False
            info["clues"] = [c for c in old if c["id"] != clue_id]
            ids = info.get("missing_ids", [])
            if clue.get("missing_id") in ids:
                ids.remove(clue["missing_id"])
                info["missing"] = max(0, info["missing"] - 1)
            info["acknowledged"] = (info.get("acknowledged", []) + [clue_id])[-300:]
        store.conn.execute("UPDATE app_meta SET value=? WHERE key=?",
                           (json.dumps(info, ensure_ascii=False), f"visual_coverage:{sid}"))
        return True


def selected(store, source, mode):
    if mode.startswith("current:"):
        return mode == f"current:{source['id']}"
    if mode == "wechat":
        return True
    status = row(store, source)["status"]
    if mode == "failed":
        return status in {"failed", "unread"} or bool(load(store,source["id"]).get("lag"))
    return mode == "suspect" and status == "partial" and not load(store,source["id"]).get("lag")


def begin_tx(store, sources):
    # Persist the whole selection before touching WeChat. Even after a crash
    # an old successful result cannot make an unfinished group look current.
    for source in sources:
        sid = source["id"]
        info = load(store, sid)
        info["status"] = "unread"
        store.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
                           (f"visual_coverage:{sid}", json.dumps(info, ensure_ascii=False)))


def finish(store, sid, report, warning, *, recheck=False):
    from .store import now_iso
    prev = load(store, sid)
    clues = {c["id"]: c for c in prev.get("clues", [])}
    ack = prev.get("acknowledged", [])
    missing = set(prev.get("missing_ids", []))
    legacy_count = max(0, prev.get("missing", 0) - len(missing))
    if recheck:
        # A recheck revisits old pages. Never revive acknowledged lines or
        # infer that an unseen gap disappeared just because OCR changed.
        missing.difference_update(report.get("recovered_ids", []))
        for key, clue in clues.items():
            clue["matched"] = key in report.get("matched_ids", [])
            if clue["matched"]:
                missing.discard(clue.get("missing_id"))
    else:
        missing.update(report.get("missing_ids", []))
    for clue in report.get("clues", []):
        if recheck and clue["id"] in ack:
            continue
        clues.setdefault(clue["id"], clue)
    result = dict(status="ok", checked_at=now_iso(), clues=list(clues.values()), acknowledged=ack,
                  missing=len(missing) + legacy_count, missing_ids=sorted(missing),
                  pages=report.get("pages", 0), warning=warning or prev.get("warning", ""))
    if isinstance(report.get("receipt"), dict):
        result["receipt"] = report["receipt"]
    if recheck:
        result["rechecked_segments"] = report.get("rechecked_segments", 0)
    return json.dumps(result, ensure_ascii=False)
