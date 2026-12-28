"""Command-line entry point for the AI parsing layer."""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from .batching import build_batches
from .cache import ResponseCache
from .client import DeepSeekClient, DeepSeekError
from .config import ConfigError, Settings, env_file_path
from .ingest import InputError, SHANGHAI, load_input, normalize_records
from .models import TasksFile
from .output import render_digest, write_outputs
from .pipeline import run_extraction
from .profiles import ProfileError, load_profile
from .prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt


def _add_parse_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", required=True, help="chatlog-keeper 的 *_messages.json 或 receive/watch 的 NDJSON")
    parser.add_argument("--profile", default="config/profile.json", help="用户档案 JSON（默认 config/profile.json）")
    parser.add_argument("--out-dir", default="out", help="结果输出目录（默认 out）")
    parser.add_argument("--source", choices=["auto", "wechat", "qq"], default="auto", help="输入来源；auto 按文件名/事件推断")
    parser.add_argument("--include-direct", action="store_true", help="同时处理私聊；默认只处理群聊")
    parser.add_argument("--conversation", action="append", default=[], help="只处理名称或 ID 包含该片段的群，可重复")
    parser.add_argument("--model", help="覆盖 DEEPSEEK_MODEL，例如 deepseek-flash 或 deepseek-v4-pro")
    parser.add_argument("--max-messages", type=int, default=120, help="每个模型批次最多消息数")
    parser.add_argument("--max-chars", type=int, default=24000, help="每个模型批次的消息正文软上限")
    parser.add_argument("--overlap-messages", type=int, default=6, help="相邻批次保留的尾部重叠消息数")
    parser.add_argument("--dry-run", action="store_true", help="不调用 API，只归一化并生成提示词预览")
    parser.add_argument("--no-cache", action="store_true", help="本次不读也不写本地 AI 响应缓存")
    parser.add_argument("--quiet", action="store_true", help="不打印逐批次进度")
    parser.add_argument("--env-file", help="指定 .env 路径；默认读取当前目录或项目目录的 .env")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="notice-parser",
        description="把 chatlog-keeper 的聊天导出解析成与本人有关、带明确时限的事务卡（DeepSeek）。",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    parse_parser = sub.add_parser("parse", help="解析一个导出文件")
    _add_parse_arguments(parse_parser)
    return parser


def _load_environment(args: argparse.Namespace) -> None:
    try:
        from dotenv import load_dotenv
    except ImportError as exc:  # pragma: no cover
        raise ConfigError("缺少 python-dotenv，请先运行：python -m pip install -r requirements.txt") from exc

    if args.env_file:
        path = env_file_path(args.env_file)
    else:
        path = env_file_path(None)
        if path is None:
            fallback = Path(__file__).resolve().parent.parent / ".env"
            path = fallback if fallback.exists() else None
    if path is not None:
        load_dotenv(dotenv_path=path, override=False)


def _now_iso() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def _build_manifest(
    *,
    args: argparse.Namespace,
    settings: Settings,
    loaded: Any,
    stats: Any,
    messages: list[Any],
    unresolved: list[Any],
    tasks_file: TasksFile,
    batch_count: int,
    ai: dict[str, Any] | None = None,
    mode: str = "parse",
) -> dict[str, Any]:
    conversations = {(m.source, m.account_id, m.conversation_id) for m in messages}
    counts = Counter(task.status for task in tasks_file.tasks)
    unresolved_reasons = Counter(record.reason for record in unresolved)
    manifest: dict[str, Any] = {
        "schema_version": "0.1",
        "mode": mode,
        "generated_at": tasks_file.generated_at,
        "input": {
            "path": str(Path(args.input)),
            "format": loaded.file_format,
            "message_records": loaded.message_events,
            "ignored_protocol_events": loaded.ignored_events,
            "source_hint": loaded.source_hint,
        },
        "profile": str(Path(args.profile)),
        "settings": {
            "provider": "DeepSeek",
            "base_url": settings.base_url,
            "model": settings.model,
            "thinking": settings.thinking,
            "prompt_version": PROMPT_VERSION,
            "temperature": settings.temperature,
            "max_tokens": settings.max_tokens,
            "max_messages_per_batch": args.max_messages,
            "max_chars_per_batch": args.max_chars,
            "overlap_messages": args.overlap_messages,
            "include_direct": bool(args.include_direct),
            "conversation_filters": list(args.conversation),
        },
        "ingest": stats.as_dict(),
        "scope": {
            "conversations": len(conversations),
            "first_message_at": min((m.ts_iso for m in messages), default=None),
            "last_message_at": max((m.ts_iso for m in messages), default=None),
        },
        "ai": ai
        or {
            "batches": batch_count,
            "batches_succeeded": 0,
            "batches_cached": 0,
            "usage": {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "prompt_cache_hit_tokens": 0,
                "total_tokens": 0,
            },
            "errors": [],
        },
        "tasks": {
            "total": len(tasks_file.tasks),
            "must_do": counts.get("must_do", 0),
            "needs_review": counts.get("needs_review", 0),
            "event": counts.get("event", 0),
        },
        "unresolved": {
            "count": len(unresolved),
            "reasons": dict(unresolved_reasons),
        },
    }
    return manifest


def _dry_run(
    *,
    args: argparse.Namespace,
    settings: Settings,
    loaded: Any,
    stats: Any,
    profile: dict[str, Any],
    messages: list[Any],
    unresolved: list[Any],
    batches: list[Any],
) -> int:
    out = Path(args.out_dir)
    prompts_dir = out / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    for batch in batches:
        prompt = (
            f"=== SYSTEM PROMPT ({PROMPT_VERSION}) ===\n{SYSTEM_PROMPT}\n\n"
            f"=== USER PROMPT ===\n{build_user_prompt(batch, profile)}\n"
        )
        (prompts_dir / f"{batch.id}.txt").write_text(prompt, encoding="utf-8")
    tasks_file = TasksFile(
        generated_at=_now_iso(),
        tasks=[],
        unresolved=unresolved,
        warnings=["dry-run：未调用 DeepSeek，未生成事务结果。"],
    )
    manifest = _build_manifest(
        args=args,
        settings=settings,
        loaded=loaded,
        stats=stats,
        messages=messages,
        unresolved=unresolved,
        tasks_file=tasks_file,
        batch_count=len(batches),
        mode="dry_run",
    )
    manifest["prompts_dir"] = str(prompts_dir)
    (out / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"dry-run 完成：{len(messages)} 条消息，{len(batches)} 个模型批次；"
        f"提示词预览在 {prompts_dir}"
    )
    print("注意：提示词文件含聊天原文与个人档案，属于敏感文件，不要上传或分享。")
    return 0


def _cmd_parse(args: argparse.Namespace) -> int:
    _load_environment(args)
    settings = Settings.from_env()
    if args.model:
        settings = dataclasses.replace(settings, model=args.model)
    if args.max_messages < 1 or args.max_chars < 1 or args.overlap_messages < 0:
        raise ConfigError("--max-messages 和 --max-chars 必须 >= 1，--overlap-messages 必须 >= 0")

    profile = load_profile(args.profile)
    source_hint = None if args.source == "auto" else args.source
    loaded = load_input(args.input, source_hint=source_hint)
    messages, unresolved, stats = normalize_records(
        loaded,
        include_direct=args.include_direct,
        conversation_filters=args.conversation,
    )
    if not messages:
        raise InputError(
            "没有可分析的群消息（默认只处理群聊；如输入只有私聊，可加 --include-direct；"
            "也可能是白名单/文件里没有群消息）。"
        )
    batches = build_batches(
        messages,
        max_messages=args.max_messages,
        max_chars=args.max_chars,
        overlap_messages=args.overlap_messages,
    )
    if args.dry_run:
        return _dry_run(
            args=args,
            settings=settings,
            loaded=loaded,
            stats=stats,
            profile=profile,
            messages=messages,
            unresolved=unresolved,
            batches=batches,
        )

    settings.require_api_key()
    cache = (
        ResponseCache(settings.cache_dir)
        if settings.cache_enabled and not args.no_cache
        else None
    )
    extractor = DeepSeekClient(settings)
    progress = None if args.quiet else (lambda line: print(line, file=sys.stderr))
    run = run_extraction(
        messages,
        profile,
        extractor,
        model=settings.model,
        cache=cache,
        max_messages=args.max_messages,
        max_chars=args.max_chars,
        overlap_messages=args.overlap_messages,
        progress=progress,
    )
    warnings: list[str] = []
    model_call_errors = [e for e in run.errors if e.get("kind") == "model_call"]
    output_errors = [e for e in run.errors if e.get("kind") in {"model_output", "item_schema"}]
    if model_call_errors:
        warnings.append(
            f"{len(model_call_errors)} 个模型批次调用失败，结果可能不完整；"
            "缓存的已完成批次会在重试时复用。详见 run_manifest.json。"
        )
    if output_errors:
        warnings.append(
            f"模型有 {len(output_errors)} 处输出不符合预期，可能遗漏个别事项；详见 run_manifest.json。"
        )
    tasks_file = TasksFile(
        generated_at=_now_iso(), tasks=run.tasks, unresolved=unresolved, warnings=warnings
    )
    ai = {
        "batches": run.batch_count,
        "batches_succeeded": run.batches_succeeded,
        "batches_cached": run.batches_cached,
        "usage": run.usage,
        "errors": run.errors,
    }
    manifest = _build_manifest(
        args=args,
        settings=settings,
        loaded=loaded,
        stats=stats,
        messages=messages,
        unresolved=unresolved,
        tasks_file=tasks_file,
        batch_count=len(batches),
        ai=ai,
        mode="parse",
    )
    digest = render_digest(tasks_file, manifest)
    paths = write_outputs(args.out_dir, tasks_file, manifest, digest)

    must = sum(1 for t in tasks_file.tasks if t.status == "must_do")
    review = sum(1 for t in tasks_file.tasks if t.status == "needs_review")
    events = sum(1 for t in tasks_file.tasks if t.status == "event")
    print(
        f"完成：必须处理 {must} 条，待确认 {review} 条，日程 {events} 条；"
        f"批次 {run.batches_succeeded}/{run.batch_count} 成功（缓存命中 {run.batches_cached}）"
    )
    print(f"输出：{paths['digest']}")
    print(f"      {paths['tasks']}")
    print(f"      {paths['manifest']}")
    if warnings:
        for warning in warnings:
            print("注意：" + warning, file=sys.stderr)
        return 3
    return 0


def main(argv: list[str] | None = None) -> int:
    # When stdout/stderr are pipes (e.g. a Windows GUI or test harness), Python
    # may pick the legacy locale codec. Force UTF-8 so Chinese diagnostics do
    # not become mojibake. Interactive consoles already use Unicode I/O.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "parse":
            return _cmd_parse(args)
    except (ConfigError, ProfileError, InputError, DeepSeekError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130
    parser.error("未知命令")
    return 2
