"""Local evidence, action and responsibility checks. No extra model requests."""
import re
import hashlib
from notice_parser.profiles import profile_for_prompt
from notice_parser.tasks import normalize_for_match as norm

FACTS = re.compile(r"https?://[^\s，。；]+|[\w.+-]+@[\w.-]+\.[a-z]+|\b[a-z]?\d{3,4}(?:室|教室)?|(?:东|西|南|北|主|综合|实验|教学)楼[a-z]?\d*|(?:pdf|docx?|xlsx?|pptx?|zip)|[一二三四五六七八九十\d]+(?:份|张|页|人|件|次)|(?:钉钉|腾讯会议|学习通|邮箱|纸质版|电子版)|(?:发送给|发给|交给|提交至|交至)[\u4e00-\u9fff]{1,5}|(?:[01]?\d|2[0-3]):\d\d",re.I)
ROLES=re.compile("班长|团支书|学习委员|组织委员|宣传委员|生活委员|负责人|学生干部|辅导员")
EXTRA=re.compile(r"补交|补充提交|还需|另需|重新提交|重新上传|重交|新增材料|改交|改为.{0,6}(纸质|电子|pdf)|更换格式")


def assessment(task,messages,profile):
    flags=task.setdefault("review_flags",[])
    task.setdefault("status",task.get("ai_status","needs_review"))
    proofs=[e for e in task["evidence"] if e.get("verified") and e["message_id"] in messages]
    if not proofs:
        return
    text="\n".join(e["quote"] for e in proofs)
    raw=norm(text)
    rendered=" ".join([task["title"],task.get("action",""),*task.get("steps",[])])
    missing=sorted(set(s for s in FACTS.findall(rendered) if norm(s) not in raw))
    facts,ctx,_=profile_for_prompt(profile,messages[proofs[0]["message_id"]])
    roles=set(ROLES.findall(str(ctx.get("my_role") or facts.get("roles") or "")))
    required=set(ROLES.findall(raw))
    conditional=re.search(r"仅限|只限|尚未|未完成|若已|如已|符合.{0,8}条件|已.{1,12}(?:无需|不用|不必)",raw)
    organize=re.search("转发|汇总|统计|收集|组织大家|通知各|负责审核",raw)
    if conditional:
        scope="条件适用"
    elif required and not roles & required:
        scope="身份待核对" if not roles else "可能与本人无关"
    elif organize:
        scope="组织或转发"
    elif re.search("仅供参考|仅供了解|知悉即可",raw):
        scope="仅供了解"
    else:
        scope="本人办理" if task["status"]!="needs_review" else "适用范围待核对"
    if scope in ("身份待核对","可能与本人无关","条件适用","仅供了解") or len(required)>1:
        flags.append("scope_check")
    if missing:
        flags.append("unsupported_detail")
        task.setdefault("uncertainties",[]).append("引文未证实："+"、".join(missing)[:180])
    if flags:
        task["status"]="needs_review"
    task["relevance_reason"]="【"+scope+"】"+("请核对 "+ "、".join(missing)[:120]+"。" if missing else "")+(task.get("relevance_reason") or "")


def completed_match(task,ev):
    from .notice_changes import same_group
    if task.get("user_status")!="done" or not same_group(task,ev):
        return False
    core=re.sub(r"^(完成|提交|填写|上交|参加)|(?:提交|上交)$","",norm(task["title"]))
    core=re.sub("电子版|纸质版","",core)
    return len(core)>=3 and core in norm(ev["quote"]) and (task.get("completed_at") or "")<(ev.get("timestamp") or "")


def supplement(db,sid,mid,msg,ev,tasks,stamp):
    line=ev["quote"]
    if not EXTRA.search(line) or re.search("无需|不用|不必|不再|取消|不需要",line):
        return
    candidates=[t for t in tasks if completed_match(t,ev)]
    if not candidates:
        return
    if any(t.get("user_status")=="open" and any(e["message_id"]==mid and e.get("verified") and norm(line) in norm(e["quote"]) for e in t["evidence"]) and EXTRA.search(t["title"]+t["action"]) for t in tasks):
        return
    key=hashlib.sha256((mid+line).encode()).hexdigest()[:20]
    db._upsert_tasks_tx([dict(id="extra_"+key,title="补充要求 · "+candidates[0]["title"] if len(candidates)==1 else "补充要求 · 请核对原事项",
        action=line,status="needs_review",review_flags=["supplement"],evidence=[ev],
        relevance_reason="同群已完成任务出现新要求，请核对原文。原完成记录保留。")],stamp)
