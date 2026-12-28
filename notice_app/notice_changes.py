"""Grounded notice corrections. All writes run inside the caller's transaction."""
from __future__ import annotations

import json
import re
from datetime import datetime
from difflib import SequenceMatcher

from notice_parser.tasks import normalize_for_match as norm


NEGATED = re.compile(r"(?:并非|未|没有|不(?:予|会|可|得|能)?|并未|无需|无须|禁止|不能再)(?:取消|延期|改期|提前|撤销)|取消不了|时间不变.*地点不变")

_TIME_CHANGE = r"(?:延期|顺延|延后|推迟|提前|改期|改时间|调整时间|时间调整|时间变更|变更时间|更改时间)"
_REVOKE = r"(?:撤回|撤销|取消|作废|无效|失效|收回|不算数|不作数)"
_REVOKE_FILLER = r"(?:刚才|刚刚|之前|此前|前面|上述|上面|原定|原|本次|此次|这次|该|这|那|的|通知|安排|申请|决定|已|已经)*"
_NEGATED_TIME = re.compile(
    r"(?:不(?:再|予|予以|会|可|得|能|用|需要|必|曾)?|未(?:曾|予)?|没(?:有|曾)?|无(?:需|须)?|非|并非|不存在)"
    r"(?:再|予以|予|需要|用|要)?"
    + _TIME_CHANGE
)
_WITHDRAW_TIME = re.compile(_REVOKE + _REVOKE_FILLER + _TIME_CHANGE)
_TIME_WITHDRAWN = re.compile(
    _TIME_CHANGE + r"(?:通知|安排|申请|决定|变更)?(?:已经|已|又)?(?:被)?(?:撤回|撤销|取消|作废|无效|失效|不作数|不算数)"
)
_KEEP_ORIGINAL_TIME = re.compile(
    r"时间(?:不变|照旧|不变动|不改|依然)|"
    r"原(?:定|来|通知|计划|安排)?(?:的)?(?:时间|日期)(?:不变|照旧|有效|执行|为准)|"
    r"(?:仍|还|还是|依旧|照|按|按照|依照|沿用|维持|保持|恢复|改回|调回|回到|退回)(?:到)?原(?:定|来|通知|计划|安排)?(?:的)?(?:时间|日期)|"
    r"恢复原(?:定|来)?(?:的)?(?:时间|日期)"
)


def time_reversal(text):
    """True for “不延期 / 撤回延期 / 取消延期 / 恢复原时间” style withdrawals."""
    value = norm(text)
    if not value:
        return False
    if _NEGATED_TIME.search(value):
        return True
    for hit in _WITHDRAW_TIME.finditer(value):
        before = value[max(0, hit.start() - 4):hit.start()]
        if not re.search(r"(?:不|未|没|无|并非|不是)(?:曾|会|予|要|用|有)?$", before):
            return True
    return bool(_TIME_WITHDRAWN.search(value) or _KEEP_ORIGINAL_TIME.search(value))


class PrepDecisionRequired(ValueError):
    """An event with open preparation needs an explicit disposition first."""

    def __init__(self, prep):
        super().__init__("原日程还有提前准备任务，请选择如何处理")
        self.prep = prep


def classify(text):
    text = norm(text)
    reversal = time_reversal(text)
    if NEGATED.search(text):
        return ""
    if re.search(r"已.{0,9}(交|填|报).{0,12}(不必|不用|无需|无须|不要|无需重复)", text):
        label = "免重复提交"
    elif re.search(r"取消(?!报名方式|资格|按钮|申请流程)|作废|撤销|不再举办|停止举办|不用交了|无需提交了|不用提交了|不再举行", text):
        label = "取消"
    elif re.search(r"仅限|只限|仅面向|只需.{1,14}(参加|提交|到场)|其他人.{0,8}(无需|不用)", text):
        label = "参与范围"
    elif re.search(r"(地点|地址|场地|教室|会议室|会场).{0,10}(改|调整|换|变动|移至|更正)|移至|改在|换到", text):
        label = "地点变更"
    elif re.search(r"(材料|文件|附件|证明|提交要求|申请表|格式).{0,8}(变更|调整|更换|新增|补充|增加)|补交|补充提交|另需|还需提交|新增材料|改交|改为.{0,8}(纸质|电子版|pdf|原件)", text):
        label = "材料变更"
    elif re.search(r"延期|延至|延长至|延后|推迟|顺延", text):
        label = "延期"
    elif re.search(r"提前(?:至|到|了)|(?:时间|截止|活动|会议|考试)提前|提前[0-9一两三四五六七八九]+[天小时]+(?:举行|开始|截止)", text):
        label = "提前"
    elif re.search(r"更正|改为|改到|改至|调整为|调整至|改期|变更", text):
        label = "通知更正"
    else:
        label = ""
    # “撤回延期 / 不延期” withdraws a timing change rather than creating a
    # new delay/cancellation. A genuine location/material change in the same
    # sentence must still be classified normally.
    if reversal and label in {"取消", "延期", "提前", "通知更正"}:
        return ""
    return label


def same_group(task, evidence):
    return any(e.get("verified") and e.get("platform") == evidence["platform"]
               and e.get("conversation_id") == evidence["conversation_id"]
               for e in task.get("evidence", []))


def match(tasks, evidence, title="", choices=None):
    pool = [t for t in tasks if t.get("user_status", "open") == "open" and same_group(t, evidence)]
    if not pool:
        return None, False
    text = norm(evidence["quote"])
    def score(t):
        name = norm(t["title"])
        core = re.sub(r"^(提交|参加|填写|上交|完成|报名|关于)|(?:提交|报名|通知)$", "", name)
        if title and name == norm(title):
            return 100
        if name and name in text:
            return 95
        if len(core) >= 2 and core in text:
            return 85
        if title and SequenceMatcher(None, norm(title), name).ratio() >= .84:
            return 80
        hit = SequenceMatcher(None, name, text).find_longest_match().size
        return 70 if hit >= 3 else 0
    ranked = sorted(((score(t), t) for t in pool), key=lambda x:x[0], reverse=True)
    top, task = ranked[0]
    if not top:
        if len(text) > 90 or not re.search(
            r"这次|本次|上条|上面|刚才|前面|之前|上述|^(?:更正|时间|地点|截止|已交|已提交|活动取消|会议取消|作业取消)", text
        ):
            return None, False
    tied = [item for score, item in ranked if score == top]
    if len(tied) > 1 and choices is not None:
        choices.extend(tied)
    return task, top == 100 and len(tied) == 1


def snapshot(task, evidence, patch):
    quotes = [e for e in task["evidence"] if e.get("verified")
              and e.get("message_id") != evidence["message_id"]
              and e.get("platform") == evidence["platform"]
              and e.get("conversation_id") == evidence["conversation_id"]]
    previous = max(quotes, key=lambda e:e.get("timestamp") or "", default={})
    values = dict(patch)
    if "action" in values:
        values["action"] = (task["action"] + "\n补充通知：" + evidence["quote"]).strip()
    return {"previous": previous,
            "changes": {k: [task.get(k), v] for k, v in values.items() if task.get(k) != v},
            "baseline": {k: task.get(k) for k in ("title", "action", "steps", "deadline", "event_start")}}


def _parse_when(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _when_text(point):
    parsed = _parse_when((point or {}).get("at"))
    if parsed:
        return f"{parsed:%m月%d日 %H:%M}"
    return (point or {}).get("raw") or "时间待确认"


def _gap_text(delta):
    total = max(0, int(delta.total_seconds()))
    hours, rest = divmod(total, 3600)
    minutes = rest // 60
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {minutes} 分钟"
    return f"{minutes} 分钟"


def _field(name):
    text = str(name or "")
    if text in {"延期", "提前", "通知更正", "改期"} or text.startswith("撤回"):
        return "时间"
    return name


def _recorded(store, tid, evidence):
    rows = store.conn.execute(
        "SELECT detail_json FROM task_events WHERE task_id=? AND kind GLOB 'notice_*'", (tid,))
    for row in rows:
        old = (json.loads(row[0]) or {}).get("source") or {}
        if (old.get("message_id") == evidence["message_id"] and old.get("part", 0) == evidence.get("part", 0)) or (
            old.get("timestamp") and old.get("timestamp") == evidence.get("timestamp")
            and norm(old.get("quote") or "") == norm(evidence.get("quote") or "")
        ):
            return True
    return False


def _stale_notice(store, detail, evidence):
    """An old withdrawal must not roll back a later notice."""
    old = detail.get("source") or {}
    if (old.get("timestamp") or "") > (evidence.get("timestamp") or ""):
        return True
    if old.get("timestamp") == evidence.get("timestamp"):
        if old.get("message_id") == evidence["message_id"]:
            return evidence.get("part", 0) < old.get("part", 0)
        rank = dict(store.conn.execute(
            "SELECT id,rowid FROM messages WHERE id IN (?,?)",
            (old.get("message_id"), evidence["message_id"])))
        if len(rank) == 2 and rank[old["message_id"]] > rank[evidence["message_id"]]:
            return True
    return False


def _active_time_notices(store, tid):
    rows = store.conn.execute(
        """SELECT id, kind, detail_json FROM task_events WHERE task_id=?
           AND kind IN ('notice_pending','notice_auto','notice_seen','notice_apply')
           ORDER BY id""", (tid,)).fetchall()
    result = []
    for row in rows:
        try:
            detail = json.loads(row[2])
        except (TypeError, ValueError):
            continue
        if _field(detail.get("label")) != "时间":
            continue
        result.append((row[0], row[1], detail))
    return result


def _point_mentioned(text, point):
    if not isinstance(point, dict):
        return False
    raw = norm(point.get("raw") or "")
    for tail in ("之前", "以前", "截至", "截止", "前"):
        if raw.endswith(tail) and len(raw) > len(tail):
            raw = raw[:-len(tail)]
            break
    if raw and raw in text:
        return True
    when = _parse_when(point.get("at"))
    if not when:
        return False
    clock = f"{when.hour}:{when.minute:02d}"
    month_day = f"{when.month}月{when.day}日"
    if clock in text and (month_day in text or f"{when.day}日" in text):
        return True
    return bool((month_day in text or clock in text)
                and re.search(r"原时间|原定|原通知|原计划|原来的时间", text))


def _reversal_target(store, tasks, ev, title=""):
    choices = []
    old, _ = match(tasks, ev, title, choices)
    if choices:
        # 同群有多件相似事项时不在未选中目标的情况下动任何一件。
        return None
    if old:
        return old
    text = norm(ev.get("quote") or "")
    active = []
    for task in tasks:
        if task.get("user_status", "open") != "open" or not same_group(task, ev):
            continue
        rows = _active_time_notices(store, task["id"])
        if rows:
            active.append((task, rows))
    mentioned = []
    for task, rows in active:
        points = []
        for _row_id, _kind, detail in rows:
            for pair in (detail.get("changes") or {}).values():
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    points.extend(p for p in pair if isinstance(p, dict))
        if any(_point_mentioned(text, p) for p in points):
            mentioned.append(task)
    if len(mentioned) == 1:
        return mentioned[0]
    if not mentioned and len(active) == 1:
        return active[0][0]
    return None


def supersede(store, tid, evidence, label):
    rows = store.conn.execute("SELECT id,detail_json FROM task_events WHERE task_id=? AND kind IN ('notice_pending','notice_auto','notice_reversal')", (tid,)).fetchall()
    updates = []
    for idx, raw in rows:
        detail = json.loads(raw)
        old = detail["source"]
        if _field(detail["label"]) != _field(label) or old.get("conversation_id") != evidence.get("conversation_id"):
            continue
        if old.get("message_id") == evidence["message_id"]:
            if evidence.get("part",0)<=old.get("part",0):
                return False
        if old.get("timestamp")==evidence.get("timestamp"):
            rank=dict(store.conn.execute("SELECT id,rowid FROM messages WHERE id IN (?,?)",(old["message_id"],evidence["message_id"])))
            if len(rank)==2 and rank[old["message_id"]]>rank[evidence["message_id"]]:
                return False
        if (old.get("timestamp") or "") > (evidence.get("timestamp") or ""):
            return False
        detail["superseded_by"] = evidence["message_id"]
        updates.append((json.dumps(detail, ensure_ascii=False), idx))
    store.conn.executemany("UPDATE task_events SET kind='notice_superseded',detail_json=? WHERE id=?", updates)
    return True


def record(store, task, evidence, label, patch, stamp, auto=False, choices=()):
    tid = task["id"]
    # Replays and the rule-based pass over the same message must be harmless.
    if _recorded(store, tid, evidence):
        return False
    detail = {"label": label, "source": evidence, **snapshot(task, evidence, patch)}
    previous = detail["previous"]
    if previous.get("timestamp") and evidence.get("timestamp") and evidence["timestamp"] < previous["timestamp"]:
        return False
    if choices:
        detail["choices"] = {t["id"]:snapshot(t, evidence, patch) for t in choices}
    if not choices and not supersede(store, tid, evidence, label):
        return False
    store._record_task_event_tx(tid, "notice_auto" if auto else "notice_pending", stamp, detail)
    store.conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (stamp, tid))
    return True


def _handle_time_reversal(store, old, evidence, stamp):
    """Withdraw a pending suggestion, or turn an applied delay into a review card."""
    tid = old["id"]
    if _recorded(store, tid, evidence):
        # The same sync may run again after the response was lost.  It must
        # neither duplicate the card nor fall through to the legacy upsert.
        return True
    active = [row for row in _active_time_notices(store, tid)
              if not _stale_notice(store, row[2], evidence)]
    if not active:
        return False
    if any(kind == "notice_pending" and detail.get("reversal") for _id, kind, detail in active):
        return True
    pending = [(row_id, kind, detail) for row_id, kind, detail in active if kind == "notice_pending"]
    executed = [(row_id, kind, detail) for row_id, kind, detail in active
                if kind in {"notice_auto", "notice_seen", "notice_apply"}]

    def retire(rows, reason):
        for row_id, _kind, detail in rows:
            detail = dict(detail)
            detail["superseded_by"] = evidence["message_id"]
            detail["superseded_reason"] = reason
            store.conn.execute(
                "UPDATE task_events SET kind='notice_superseded',detail_json=? WHERE id=?",
                (json.dumps(detail, ensure_ascii=False), row_id))

    if pending and not executed:
        retire(pending, "reversal_pending")
        store._record_task_event_tx(tid, "notice_reversal", stamp, {
            "source": evidence, "label": pending[-1][2].get("label") or "延期",
            "withdrew_pending": [row_id for row_id, _kind, _detail in pending],
            "latest_quote": evidence["quote"]})
        store.conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (stamp, tid))
        return True
    if not executed:
        return False

    task = store.get_task(tid)
    if not task or task.get("user_status") != "open":
        return False
    event_id, _kind, detail = executed[-1]
    changes = detail.get("changes") or {}
    time_fields = [key for key in ("deadline", "event_start")
                   if isinstance(changes.get(key), (list, tuple)) and len(changes[key]) == 2]
    if len(time_fields) != 1:
        return False
    which = time_fields[0]
    original, proposed = changes[which]
    if not isinstance(original, dict) or not isinstance(proposed, dict) or not original.get("at"):
        return False
    current = task.get(which) if isinstance(task.get(which), dict) else {}

    manual = bool(current.get("manual"))
    if not manual:
        later_events = store.conn.execute(
            "SELECT kind,detail_json FROM task_events WHERE task_id=? AND id>? ORDER BY id",
            (tid, event_id)).fetchall()
        for row in later_events:
            kind = row[0]
            if kind == "user_deadline":
                manual = True
                break
            if kind == "user_edit":
                try:
                    edited = (json.loads(row[1]) or {}).get("changes") or {}
                except (TypeError, ValueError):
                    edited = {}
                if which in edited:
                    manual = True
                    break
    same_time = _parse_when(current.get("at")) == _parse_when(proposed.get("at"))
    can_restore = bool(not manual and same_time)
    original_when = _parse_when(original.get("at"))
    current_when = _parse_when(current.get("at"))
    earlier = bool(original_when and current_when and original_when < current_when)
    field_label = {"deadline": "截止时间", "event_start": "开始时间"}[which]
    if manual:
        warning = f"你已手动修改过{field_label}，不能自动恢复到旧时间；将保留你手动设置的时间。"
    elif not same_time:
        warning = f"{field_label}在自动改期后又发生了变化，不能自动恢复到旧时间；将保留当前时间。"
    elif earlier:
        gap = _gap_text(current_when - original_when)
        warning = (f"较早时间风险：恢复后{field_label}将由 {_when_text(current)} 提前到 "
                   f"{_when_text(original)}（早 {gap}）。请先核对最新原文和原通知，"
                   "确认确实要恢复较早时间后再采纳。")
    else:
        warning = f"恢复后{field_label}将改为 {_when_text(original)}，请核对最新原文后再采纳。"
    base_label = "撤回提前" if detail.get("label") == "提前" else (
        "撤回延期" if detail.get("label") == "延期" else "撤回改期")
    if manual:
        label = base_label + "（已手动修改时间，保留现状）"
    elif not same_time:
        label = base_label + "（时间已变化，仅可保留）"
    elif earlier:
        label = base_label + "（较早时间风险，请先核对）"
    else:
        label = base_label

    snap = snapshot(task, evidence, {which: original})
    card = {
        "label": label, "source": evidence, **snap,
        "original": original, "current": current, "latest_quote": evidence["quote"],
        "earlier_risk": earlier, "can_restore": can_restore,
        "manual_protected": manual, "warning": warning,
        "reversal": {"of": detail.get("label"), "event_id": event_id, "field": which,
                     "original": original, "current": current,
                     "latest_quote": evidence["quote"], "earlier_risk": earlier,
                     "can_restore": can_restore, "manual_protected": manual},
    }
    retire(pending + executed, "reversal_pending")
    store._record_task_event_tx(tid, "notice_pending", stamp, card)
    store.conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (stamp, tid))
    return True


def grounded(point, quote):
    if not point.get("at"):
        return False
    if point.get("raw") and norm(point["raw"]) in norm(quote):
        return True
    # An exact month/day and clock can ground a correction directly, even
    # when the short raw label in an older parsed record is out of date.
    try:
        dt = datetime.fromisoformat(point["at"])
    except (ValueError, TypeError):
        return False
    return bool(re.search(fr"(?<!\d)0?{dt.month}月0?{dt.day}日0?{dt.hour}:{dt.minute:02d}(?!\d)", norm(quote)))


def intercept(store, existing, task, stamp, pending_ids):
    """Return True if a proposal replaced an unsafe AI upsert."""
    for ev in sorted(task.get("evidence", []), key=lambda e:e.get("timestamp") or "", reverse=True):
        if not ev.get("verified") or ev.get("platform") not in ("qq", "wechat") or not ev.get("conversation_id"):
            continue
        if pending_ids and ev["message_id"] not in pending_ids:
            continue
        quote = ev.get("quote", "")
        label = classify(quote)
        if ev.get("is_self"):
            continue
        if not label and time_reversal(quote):
            original = _reversal_target(store, existing, ev, task["title"])
            if original and _handle_time_reversal(store, original, ev, stamp):
                return True
        if not label:
            if NEGATED.search(norm(quote)):
                original, _ = match(existing, ev, task["title"])
                if original and norm(original["title"]) == norm(task["title"]):
                    # A negated correction must not fall through to the
                    # legacy same-title match and move the original task.
                    return True
            continue
        choices = []
        old, unique = match(existing, ev, task["title"], choices)
        if not old:
            continue
        if any(e["message_id"] == ev["message_id"] for e in old["evidence"]):
            continue
        patch = {}
        for key in ("deadline", "event_start"):
            point = task.get(key) or {}
            before = old.get(key) or {}
            if (grounded(point, ev["quote"]) and point["at"] != before.get("at")
                    and not any(str(f).startswith(key + "_") for f in task.get("review_flags", []))):
                patch[key] = point
        timing = label in {"延期", "提前", "通知更正"}
        if label in {"地点变更", "材料变更", "参与范围", "免重复提交"} or not patch and label != "取消":
            patch["action"] = ev["quote"]
        if label == "取消":
            patch.clear()
        auto = (unique and timing and len(patch) == 1 and "action" not in patch
                and task.get("status") in ("must_do", "event") and not task.get("review_flags")
                and not re.search(r"可能|暂定|待定|是否|也许|拟|[?？]|如果|预计|或许|听说|建议|打算|尚未|考虑|征求|计划|有望", ev["quote"])
                and (task.get("confidence") or 0) >= 0.85
                and old.get("ai_status") in {"must_do", "event"}
                and not old.get("review_flags")
                and not any((old.get(k) or {}).get("manual") for k in ("deadline", "event_start"))
                and not old.get("recurrence") and not old.get("review_confirmed")
                and all((old.get(k) or {}).get("at") for k in patch))
        if {"scope_check","unsupported_detail"} & set(task.get("review_flags",[])):
            auto=False
        if auto:
            original_text=store.conn.execute("SELECT content FROM messages WHERE id=?",(ev["message_id"],)).fetchone()
            if original_text and NEGATED.search(norm(original_text[0])):
                auto=False
            simultaneous=store.conn.execute("""SELECT content FROM messages WHERE ts_iso=? AND
                source_id=(SELECT source_id FROM messages WHERE id=?) AND id<>?""",
                (ev.get("timestamp"),ev["message_id"],ev["message_id"]))
            if any(classify(r[0]) or NEGATED.search(norm(r[0])) for r in simultaneous):
                auto=False
        if auto:
            key = next(iter(patch))
            later = patch[key]["at"] > old[key]["at"]
            if (label == "提前" and later) or (label == "延期" and not later):
                auto = False
            elif label == "通知更正":
                label = "延期" if later else "提前"
        if auto:
            # A change to one field must not erase the other time, steps or title.
            for k in ("deadline", "event_start", "action", "steps", "title"):
                task[k] = patch.get(k, old.get(k))
        recorded = record(store, old, ev, label, patch, stamp, auto=auto, choices=choices)
        if not recorded or not auto:
            return True
        task["id"] = old["id"]
        return False
    return False


def scan_messages(store, source_id, message_ids, stamp):
    """Catch cancellation, location and eligibility notices with no AI task/time."""
    if not message_ids:
        return
    group = store.conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    if not group:
        return
    tasks = None
    for mid in message_ids:
        msg = store.conn.execute("SELECT * FROM messages WHERE id=? AND source_id=?", (mid, source_id)).fetchone()
        if not msg or msg["is_self"]:
            continue
        for part,line in enumerate(re.split(r"[\n。；;]+",msg["content"])):
            label = classify(line)
            reverse = None
            time_reverse = False
            from .quality import EXTRA,supplement
            if not label:
                if re.search(r"不(?:会|予)?取消|未取消|并非取消|照常举行|恢复举行", line):
                    reverse = "取消"
                elif time_reversal(line):
                    time_reverse = True
                elif "地点不变" in line:
                    reverse = "地点变更"
                elif not EXTRA.search(line):
                    continue
            ev = dict(message_id=mid, part=part, quote=line[:600], platform=group["source"],
                      conversation_id=group["conversation_id"], conversation_name=group["conversation_name"],
                      sender_name=msg["sender_name"], timestamp=msg["ts_iso"], verified=True)
            if tasks is None:
                tasks = store.list_tasks()
            if EXTRA.search(line):
                supplement(store,source_id,mid,msg,ev,tasks,stamp)
            if not label and not reverse and not time_reverse:
                continue
            if time_reverse:
                old = _reversal_target(store, tasks, ev)
                if old:
                    _handle_time_reversal(store, old, ev, stamp)
                continue
            choices = []
            old, _ = match(tasks, ev, choices=choices)
            if not old or (not reverse and any(e["message_id"] == mid for e in old["evidence"])):
                continue
            if reverse:
                if not choices and supersede(store, old["id"], ev, reverse):
                    store._record_task_event_tx(old["id"], "notice_reversal", stamp, {"source":ev,"label":reverse})
                continue
            patch = {} if label == "取消" else {"action": ev["quote"]}
            record(store, old, ev, label, patch, stamp, choices=choices)


def inbox(store):
    with store._lock:
        rows = store.conn.execute("""SELECT e.*, t.title FROM task_events e JOIN tasks t ON t.id=e.task_id
            WHERE e.kind IN ('notice_pending','notice_auto') AND t.user_status='open'
            ORDER BY e.id DESC""").fetchall()
    return [dict(id=r["id"], task_id=r["task_id"], title=r["title"], at=r["at"],
                 auto=r["kind"] == "notice_auto",
                 **{k:v for k,v in json.loads(r["detail_json"]).items() if k != "baseline"}) for r in rows]


def resolve(store, event_id, decision, stamp, target_id=None, *, prep_disposition=None):
    """Use only previously saved values, never a client-supplied patch."""
    with store._lock, store.conn:
        row = store.conn.execute("""SELECT * FROM task_events WHERE id=?
            AND kind IN ('notice_auto','notice_pending')""", (event_id,)).fetchone()
        if not row:
            raise ValueError("这条变更已处理，请刷新")
        data = json.loads(row["detail_json"])
        tid = row["task_id"]
        if data.get("reversal") and row["kind"] == "notice_pending":
            if decision in ("restore", "undo"):
                decision = "apply"
            elif decision == "seen":
                decision = "keep"
        if data.get("choices") and decision != "keep":
            if not isinstance(target_id, str) or target_id not in data["choices"]:
                raise ValueError("同群有多件相似事项，请先选中对应的一件")
            tid = target_id
            data.update(data["choices"][tid])
            data.pop("choices")
        task = store.get_task(tid)
        if not task or task["user_status"] != "open":
            raise ValueError("原任务已经处理")
        if row["kind"] == "notice_auto":
            if decision == "undo":
                for key, (old, new) in data["changes"].items():
                    if key not in ("deadline", "event_start") or task[key] != new or not old:
                        raise ValueError("任务时间已再次调整，不能撤销旧改期")
                    column, at = ("deadline_json", "deadline_at") if key == "deadline" else ("event_start_json", "event_at")
                    store.conn.execute(f"UPDATE tasks SET {column}=?, {at}=?, snoozed_until=NULL WHERE id=?",
                                       (json.dumps(old, ensure_ascii=False), old["at"], tid))
            elif decision != "seen":
                raise ValueError("请选择已读或撤销改期")
        elif decision not in ("apply", "keep", "dismiss"):
            raise ValueError("无效操作")
        elif decision != "keep":
            if data.get("reversal") and data.get("can_restore") is False:
                raise ValueError(data.get("warning") or "该时间已变化，不能自动恢复；请保留现状")
            if any(task[k] != v for k,v in data["baseline"].items()):
                raise ValueError("原任务已有更新，为避免覆盖，请保留现状并手动编辑")
            cancel = data["label"] == "取消"
            if decision == "dismiss" and data["label"] not in ("免重复提交", "参与范围"):
                raise ValueError("此类变更不能直接归档")
            if cancel or decision == "dismiss":
                from . import event_prep

                prep = event_prep.open_prep_summary(store, tid)
                if prep is not None:
                    if prep_disposition not in ("keep", "dismiss"):
                        raise PrepDecisionRequired(prep)
                    if prep_disposition == "dismiss":
                        for prep_id in prep["task_ids"]:
                            store.conn.execute(
                                "UPDATE tasks SET user_status='dismissed', dismissed_at=?, "
                                "snoozed_until=NULL WHERE id=? AND user_status='open'",
                                (stamp, prep_id),
                            )
                store.conn.execute("""UPDATE tasks SET user_status='dismissed', dismissed_at=?,
                    snoozed_until=NULL WHERE id=?""", (stamp, task["id"]))
            else:
                for key, pair in data["changes"].items():
                    value = pair[1]
                    if key == "action":
                        store.conn.execute("UPDATE tasks SET action=? WHERE id=?", (value, task["id"]))
                    elif key in ("deadline", "event_start"):
                        column, at = ("deadline_json", "deadline_at") if key == "deadline" else ("event_start_json", "event_at")
                        store.conn.execute(f"UPDATE tasks SET {column}=?, {at}=?, snoozed_until=NULL WHERE id=?",
                                           (json.dumps(value, ensure_ascii=False), value["at"], task["id"]))
            proof = [data["source"], *task["evidence"]]
            store.conn.execute("UPDATE tasks SET evidence_json=? WHERE id=?",
                               (json.dumps(proof, ensure_ascii=False), task["id"]))
        store.conn.execute("UPDATE task_events SET kind=?,task_id=?,detail_json=? WHERE id=?",
                           ("notice_" + decision, tid, json.dumps(data, ensure_ascii=False), event_id))
        store.conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (stamp, task["id"]))
        store._record_task_event_tx(task["id"], "user_notice", stamp, {"decision": decision, "label":data["label"]})
