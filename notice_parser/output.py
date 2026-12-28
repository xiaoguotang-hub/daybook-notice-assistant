"""Write tasks.json / digest.md and human-readable review reasons."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from .ingest import SHANGHAI
from .models import TaskOut, TasksFile, TimePointOut


FLAG_LABELS: dict[str, str] = {
    "damaged_record": "部分字段已隔离，原始记录保留在本机，请核对",
    "scope_check":"请确认适用身份、分工或前置条件",
    "unsupported_detail":"部分行动细节在引文中未找到，请以原文为准",
    "supplement":"已完成事项有新的补充要求",
    "local_risk": "模型未引用这条重要消息，请核对原文",
    "title_missing": "事项标题缺失",
    "action_missing": "缺少需要用户执行的动作",
    "relevance_reason_missing": "缺少‘与我有关’的判断依据",
    "evidence_missing": "没有提供原文证据",
    "evidence_message_invalid": "引用了不在本批次中的消息",
    "evidence_quote_empty": "有一条证据的引文为空",
    "evidence_quote_unverified": "引文在对应消息原文中找不到",
    "no_verified_evidence": "没有任何一条证据通过原文校验",
    "low_confidence": "模型置信度偏低",
    "confidence_invalid": "置信度不是有效数字",
    "confidence_out_of_range": "置信度超出 0 到 1",
    "maybe_without_time": "标为可能相关但没有可识别的时间表达",
}
for _prefix, _label in (("deadline", "截止时间"), ("event_start", "活动时间")):
    FLAG_LABELS.update(
        {
            f"{_prefix}_ambiguous": f"{_label}含有暂定、区间或相对表述，请核对推算时间",
            f"{_prefix}_literal_mismatch": f"{_label}与原文中的日期或时刻不符",
            f"{_prefix}_date_end_invalid": f"{_label}只写日期，换算结果却不是当天结束",
            f"{_prefix}_precision_invalid": f"{_label}的精度字段无效",
            f"{_prefix}_time_invalid": f"{_label}不是合法的 ISO 时间",
            f"{_prefix}_timezone_missing": f"{_label}缺少时区",
            f"{_prefix}_time_unresolved": f"{_label}声称精确却无法解析",
            f"{_prefix}_raw_missing": f"{_label}缺少原文时间表达",
            f"{_prefix}_not_grounded": f"{_label}的原文时间表达未出现在被引消息中",
            f"{_prefix}_before_message": f"{_label}早于消息发送时间，可能换算错误",
            f"{_prefix}_missing": f"缺少{_label}",
            f"{_prefix}_unresolved": f"{_label}无法解析",
        }
    )


def _fmt_iso(iso: str | None, *, with_date: bool = True) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(SHANGHAI)
    except ValueError:
        return iso
    return dt.strftime("%Y-%m-%d %H:%M" if with_date else "%H:%M")


def _fmt_timepoint(tp: TimePointOut | None) -> str:
    if tp is None:
        return "未写明"
    if not tp.at:
        prefix = "时间不明确"
        if tp.raw:
            prefix += f"（原文：{tp.raw}）"
        return prefix
    if tp.precision == "date":
        try:
            dt = datetime.fromisoformat(tp.at).astimezone(SHANGHAI)
            value = f"{dt.strftime('%Y-%m-%d')} 当天结束前"
        except ValueError:
            value = tp.at
    else:
        value = _fmt_iso(tp.at)
    if tp.raw:
        value += f"（原文：{tp.raw}）"
    return value


def _platform_label(value: str) -> str:
    return {"wechat": "微信", "qq": "QQ"}.get(value, value or "未知来源")


def _render_task(task: TaskOut, index: int) -> list[str]:
    lines = [f"### {index}. {task.title}", ""]
    if task.status == "must_do":
        lines.append(f"- 截止：{_fmt_timepoint(task.deadline)}")
        if task.event_start and task.event_start.at:
            lines.append(f"- 活动时间：{_fmt_timepoint(task.event_start)}")
    elif task.status == "event":
        lines.append(f"- 时间：{_fmt_timepoint(task.event_start)}")
        if task.deadline and (task.deadline.at or task.deadline.raw):
            lines.append(f"- 截止：{_fmt_timepoint(task.deadline)}")
    else:
        if task.deadline and (task.deadline.at or task.deadline.raw):
            lines.append(f"- 截止：{_fmt_timepoint(task.deadline)}")
        if task.event_start and (task.event_start.at or task.event_start.raw):
            lines.append(f"- 时间：{_fmt_timepoint(task.event_start)}")

    if task.steps:
        lines.append("- 步骤：" + " → ".join(task.steps))
    elif task.action:
        lines.append(f"- 要做：{task.action}")
    if task.action and task.steps:
        lines.append(f"- 说明：{task.action}")
    if task.relevance_reason:
        lines.append(f"- 为什么与你有关：{task.relevance_reason}")

    shown_quotes = 0
    for evidence in task.evidence:
        if not evidence.verified:
            continue
        when = _fmt_iso(evidence.timestamp)
        where = _platform_label(evidence.platform)
        source = " · ".join(part for part in (where, evidence.conversation_name, evidence.sender_name, when) if part)
        lines.append(f"- 来源：{source}")
        lines.append(f"- 原文：「{evidence.quote}」")
        shown_quotes += 1
        if shown_quotes >= 2:
            break
    unverified = sum(1 for evidence in task.evidence if not evidence.verified)
    if unverified:
        lines.append(f"- 注意：另有 {unverified} 条证据未通过原文校验。")

    if task.status == "needs_review":
        reasons = "；".join(FLAG_LABELS.get(flag, flag) for flag in task.review_flags) or "需人工核对"
        lines.append(f"- 待核对：{reasons}")
    if task.uncertainties:
        lines.append("- 不确定：" + "；".join(task.uncertainties))
    lines.append("")
    return lines


def render_digest(tasks_file: TasksFile, manifest: dict[str, Any]) -> str:
    tasks = tasks_file.tasks
    must = [task for task in tasks if task.status == "must_do"]
    review = [task for task in tasks if task.status == "needs_review"]
    events = [task for task in tasks if task.status == "event"]
    lines: list[str] = [
        "# 群通知事务摘要",
        "",
        f"> 生成时间：{_fmt_iso(tasks_file.generated_at)}。自动抽取结果仅供筛选，重要事项请点回原文核对。",
        "",
        f"- 已处理消息：{manifest.get('ingest', {}).get('selected_messages', 0)} 条",
        f"- 模型批次：{manifest.get('ai', {}).get('batches', 0)} 个，"
        f"成功 {manifest.get('ai', {}).get('batches_succeeded', 0)} 个",
        f"- 结果：必须处理 {len(must)} 条；待确认 {len(review)} 条；日程 {len(events)} 条",
        "",
    ]

    for warning in tasks_file.warnings:
        lines.append(f"> **注意：** {warning}")
    if tasks_file.warnings:
        lines.append("")

    if not tasks:
        lines.extend(["本次没有筛出满足条件的事项。", ""])

    def section(title: str, items: list[TaskOut]) -> None:
        if not items:
            return
        lines.extend([f"## {title}（{len(items)}）", ""])
        for index, task in enumerate(items, start=1):
            lines.extend(_render_task(task, index))

    section("必须处理", must)
    section("待确认", review)
    section("日程 / 活动", events)

    unresolved = tasks_file.unresolved
    if unresolved:
        grouped: dict[tuple[str, str], list[str]] = defaultdict(list)
        for record in unresolved:
            grouped[(record.source, record.conversation_name)].append(record.timestamp)
        lines.extend(
            [
                f"## 未能读取的媒体消息（{len(unresolved)} 条）",
                "",
                "当前解析层只处理文字；图片、语音、视频里的通知不会自动进入上面的事务列表，请回原群核对：",
                "",
            ]
        )
        for (source, name), timestamps in sorted(grouped.items()):
            latest = _fmt_iso(max(timestamps))
            lines.append(f"- {_platform_label(source)}「{name}」：{len(timestamps)} 条（最近 {latest}）")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_outputs(
    out_dir: str | Path,
    tasks_file: TasksFile,
    manifest: dict[str, Any],
    digest: str,
) -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tasks_path = out / "tasks.json"
    digest_path = out / "digest.md"
    manifest_path = out / "run_manifest.json"
    tasks_path.write_text(
        json.dumps(tasks_file.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    digest_path.write_text(digest, encoding="utf-8")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "tasks": str(tasks_path),
        "digest": str(digest_path),
        "manifest": str(manifest_path),
    }
