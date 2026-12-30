"""Offline checks and resumable stages for an explicitly requested sync."""
import hashlib
import json
import re
from dataclasses import asdict
from notice_parser.ingest import LoadedInput, RawEnvelope
from notice_parser.pipeline import ExtractionRun
from notice_parser.tasks import _evidence_out


def identity(source):
    return [source[k] for k in ("account_id", "conversation_id", "conversation_name")]


_READ_CHECKPOINT_VERSION = 1


def save_read_checkpoint(store, source, snapshot):
    """Persist one verified page boundary for a later explicit resume."""

    payload = {"version": _READ_CHECKPOINT_VERSION, "group": identity(source),
               "snapshot": snapshot}
    store.set_meta(f"visual_read_checkpoint:{source['id']}",
                   json.dumps(payload, ensure_ascii=False))


def load_read_checkpoint(store, source):
    key = f"visual_read_checkpoint:{source['id']}"
    raw = store.get_meta(key)
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        if (not isinstance(obj, dict) or obj.get("version") != _READ_CHECKPOINT_VERSION
                or obj.get("group") != identity(source) or not isinstance(obj.get("snapshot"), dict)):
            raise ValueError("checkpoint identity/version")
        snap = obj["snapshot"]
        if (type(snap.get("page")) is not int or snap["page"] < 0
                or not isinstance(snap.get("anchor"), list)
                or not all(isinstance(x, str) for x in snap["anchor"])
                or not all(isinstance(x, list) and all(isinstance(t, str) for t in x)
                           for x in (snap.get("lines"), snap.get("previous_chunk"),
                                     snap.get("first_chunk"), snap.get("warnings")))
                or not isinstance(snap.get("diagnostic"), dict)
                or (snap.get("start") is not None and type(snap.get("start")) is not int)
                or not isinstance(snap.get("seeking_time"), bool)):
            raise ValueError("checkpoint snapshot shape")
        return snap
    except (TypeError, ValueError, KeyError):
        clear_read_checkpoint(store, source["id"])
        return None


def clear_read_checkpoint(store, source_id):
    with store._lock, store.conn:
        store.conn.execute("DELETE FROM app_meta WHERE key=?", (f"visual_read_checkpoint:{source_id}",))


def save_capture(store, source, captured):
    payload = dict(captured, loaded=asdict(captured["loaded"]), group=identity(source))
    store.set_meta(f"capture:{source['id']}", json.dumps(payload, ensure_ascii=False))


def has_capture(store, source):
    return bool(store.get_meta(f"capture:{source['id']}"))


def resume(store, source, suspect):
    raw = store.get_meta(f"capture:{source['id']}")
    if not raw:
        return None
    obj = json.loads(raw)
    if obj.pop("group") != identity(source):
        raise ValueError("群信息已改变")
    if suspect and not obj["recheck"]:
        raise ValueError("存在其他模式的未提交记录，请先按原模式恢复")
    data = obj["loaded"]
    data["envelopes"] = [RawEnvelope(**e) for e in data["envelopes"]]
    obj["loaded"] = LoadedInput(**data)
    obj["restored"] = True
    obj["warning"] = "已恢复上次中断的采集，本轮未读此后消息，请再手动同步。" + (obj["warning"] or "")
    return obj


def signature(messages, profile, model):
    from notice_parser.prompt import PROMPT_VERSION
    data = [PROMPT_VERSION, model, profile, [(m.id, m.ts, m.content, m.conversation_name) for m in messages]]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def analyze(store, sid, extract, messages, profile, extractor, **kwargs):
    key = f"analysis:{sid}"
    sig = signature(messages, profile, kwargs["model"])
    try:
        cache = json.loads(store.get_meta(key) or "{}")
        if cache.get("signature") == sig:
            return ExtractionRun(**cache["run"])
    except (TypeError,ValueError,KeyError,AttributeError):
        with store._write_scope():
            store.quarantine_keys([key])
    return extract(messages, profile, extractor, **kwargs)


ACTION=r"提交|填写|报名|上交|报送|参加|到场|签到|上传|完成|缴费|转发|统计|收集|交齐|补交|回复|携带|确认|参加考试|集合"
WHEN=r"截止|今晚|明天|今天|明早|明晚|明日|后天|午休前|放学后|今晚|(?:周|星期)[一二三四五六日天]|[一二三四五六七八九十半\d](?:日|号|点|时|月|:|：|小时内|分钟内)|限时"
WHO=r"@所有人|@全体成员|务必|必须|各班|团支书|全体|逾期|请大家"


def positive(text):
    return re.sub(r"(?:已.{0,8}(?:提交|填报|报名|完成).{0,6})?(?:无需|不用|不必|禁止|不要|无须)[^，,。；;\n]*","",text)


def important(text):
    text=positive(text)
    return bool(not re.search(r"取消|作废|撤销|延期|更正|推迟",text)
                and re.search(ACTION,text) and re.search(WHEN,text) and re.search(WHO,text))


def requirements(content):
    from notice_parser.tasks import normalize_for_match as norm
    whole=norm(content)
    if not re.search(WHO,whole) or not re.search(WHEN,whole):
        return
    for part in re.split(r"[\n。！？；;]+|[,，](?=(?:明早|明天|今晚|后天|另外|并且|还需|上传|提交))",content):
        line=norm(part)
        if not line or not re.search(ACTION,positive(line)) or re.search("取消|作废|撤销|延期|更正|推迟",line) or re.fullmatch(r"已(?:提交|完成|报名|上交).*",line):
            continue
        yield part.strip(),line


def covers(task,line):
    from notice_parser.tasks import normalize_for_match as norm
    output=norm(" ".join([task.get("title",""),task.get("action",""),*task.get("steps",[])]))
    for match in re.finditer(ACTION,positive(line)):
        verb=match.group()
        tail=re.split("[,，]",positive(line)[match.end():])[0][:10]
        if verb not in output and not (len(tail)>=2 and tail in output):
            return False
        if len(tail)>=2 and not any(tail[i:i+2] in output for i in range(len(tail)-1)):
            return False
    return True


def checkpoint(store, sid, messages, profile, model, run, pending):
    data = asdict(run)
    data["tasks"]=[t for t in data["tasks"] if "local_risk" not in t.get("review_flags",[])]
    from notice_parser.tasks import normalize_for_match as norm
    from .quality import assessment
    by_id={m.id:m for m in messages}
    quotes = {}
    for task in data["tasks"]:
        if not task.get("_checked"):
            assessment(task,by_id,profile)
            task["_checked"]=True
        for e in task["evidence"]:
            if e.get("verified"):
                quotes.setdefault(e["message_id"], []).append((norm(e["quote"]),task))
    for m in pending:
        if m.is_self:
            continue
        # Compare individual action clauses. A citation of another line in
        # the same OCR block is not evidence for this instruction.
        for part,line in requirements(m.content):
            if any((line in q or q in line) and covers(t,line) for q,t in quotes.get(m.id, ())):
                continue
            risk_id = "risk_" + hashlib.sha256((m.id+"|"+line).encode()).hexdigest()[:20]
            if any(t["id"] == risk_id for t in data["tasks"]):
                continue
            data["tasks"].append(dict(
                id=risk_id, title="待核对 · " + part[:45], action=part[:600],
                status="needs_review", ai_category="maybe", review_flags=["local_risk"],
                relevance_reason="原文包含人员要求、时间和行动词，模型未完整引用，请核对",
                evidence=[asdict(_evidence_out(m, part[:600], True))]))
    store.set_meta(f"analysis:{sid}", json.dumps(dict(signature=signature(messages,profile,model),run=data), ensure_ascii=False))
    return data["tasks"]
