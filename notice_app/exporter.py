"""Adapter for chatlog-keeper's local, read-only receive command."""
from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from notice_parser.ingest import LoadedInput, load_input_text
from .paths import PROJECT_ROOT


class ExporterError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


ERROR_HINTS = {
    "invalid_request": "会话范围参数无效",
    "invalid_window": "时间窗无效，可能是本机时间被调整",
    "scope_mismatch": "读取范围与导出器要求不一致",
    "state_busy": "已有另一个读取进程在运行",
    "invalid_state": "导出器状态文件无效",
    "source_unavailable": "找不到本机聊天数据，或微信/QQ 未登录、数据不可读",
    "read_failed": "读取本机聊天数据库失败，请确认客户端仍已登录",
    "unreadable_record": "存在无法读取的聊天记录；为避免漏消息，本轮已停止",
    "window_too_large": "本次时间窗内消息过多，需要缩小时间窗",
    "frame_too_large": "单条聊天记录过大，无法通过导出器读取",
    "invalid_stream": "导出器返回的数据流不完整",
    "incomplete_window": "本轮读取不完整，未更新同步进度",
    "invalid_record": "聊天记录格式异常",
    "invalid_cursor": "读取游标失效，未更新同步进度",
    "timeout": "导出器执行超时",
    "executable_missing": "没有找到 chatlog-keeper 导出器",
}


def friendly_error(code: str, message: str = "") -> str:
    hint = ERROR_HINTS.get(code)
    if hint and message and message != code:
        return f"{hint}（{code}）"
    if hint:
        return f"{hint}（{code}）"
    return "导出器返回未知错误，请检查本机客户端与导出器状态"


@dataclass(frozen=True)
class ExporterCommand:
    argv: tuple[str, ...]
    cwd: Path
    mode: str


def resolve_exporter_command(project_root: str | Path | None = None) -> ExporterCommand | None:
    root = Path(project_root) if project_root else PROJECT_ROOT
    explicit = os.environ.get("CHATLOG_KEEPER_BIN")
    if explicit:
        path = Path(explicit).expanduser()
        if path.exists():
            return ExporterCommand((str(path),), root, "exe")
        if path.exists() is False and path.is_dir():
            pass
        # A non-existent explicit path is a configuration error, not a cue to
        # silently use a different tool.
        return None

    source_hint = os.environ.get("CHATLOG_KEEPER_SRC")
    candidates: list[ExporterCommand] = []
    frozen = bool(getattr(sys, "frozen", False))
    if source_hint and not frozen:
        candidates.append(
            ExporterCommand(
                (sys.executable, "-m", "chatlog_keeper.cli"),
                Path(source_hint).expanduser(),
                "python-source",
            )
        )
    tool_dir = root / "tools" / "chatlog-keeper"
    if not frozen and (tool_dir / "chatlog_keeper" / "cli.py").exists():
        candidates.append(
            ExporterCommand(
                (sys.executable, "-m", "chatlog_keeper.cli"), tool_dir, "python-source"
            )
        )
    exe = tool_dir / "chatlog-keeper.exe"
    if exe.exists():
        candidates.append(ExporterCommand((str(exe),), root, "exe"))
    on_path = shutil.which("chatlog-keeper")
    if on_path:
        candidates.append(ExporterCommand((on_path,), root, "exe"))
    return candidates[0] if candidates else None


def _error_from_stderr(stderr: str) -> tuple[str, str]:
    for line in reversed([line.strip() for line in stderr.splitlines() if line.strip()]):
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("event") == "error":
            return str(payload.get("code") or "unknown"), str(payload.get("message") or "")
    text = " ".join(stderr.split())[:300]
    return "unknown", text


def locator(row):
    return hashlib.sha256(row["source_offset"].encode()).hexdigest()


@dataclass
class QQInput(LoadedInput):
    gaps: dict
    gap_reasons: dict = field(default_factory=dict)


class ChatlogKeeper:
    """Calls chatlog-keeper as an isolated, read-only subprocess."""

    def __init__(self, *, project_root: str | Path | None = None, timeout: float = 120.0):
        self.project_root = Path(project_root) if project_root else PROJECT_ROOT
        self.timeout = timeout
        self.command = resolve_exporter_command(self.project_root)

    @property
    def available(self) -> bool:
        return self.command is not None

    def describe(self) -> dict[str, Any]:
        if self.command is None:
            return {"available": False, "mode": "missing"}
        return {
            "available": True,
            "mode": self.command.mode,
            # Do not include local absolute paths in the dashboard API.
            "executable": Path(self.command.argv[0]).name,
        }

    def _run(
        self, args: list[str], *, input_text: str | None = None, timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        if self.command is None:
            raise ExporterError("executable_missing", friendly_error("executable_missing"))
        argv = [*self.command.argv, *args]
        if (self.command.mode == "python-source" and args[:2] == ["receive","--once"]
                and json.loads(input_text or "{}").get("source") == "qq"):
            argv = [self.command.argv[0], "-B", str(Path(__file__).with_name("qq_window.py")), *args]
        env = os.environ.copy()
        for key in list(env):
            if "DEEPSEEK" in key.upper() and "KEY" in key.upper():
                env.pop(key)
        # chatlog-keeper's default Windows data dir may be unreadable for a
        # (possibly restricted) user profile. Keep its cache inside our project.
        private_dir = self.project_root / "data" / "chatlog-keeper"
        private_dir.mkdir(parents=True, exist_ok=True)
        env.setdefault("CHATLOG_KEEPER_DATA_DIR", str(private_dir))
        kwargs: dict[str, Any] = {
            "input": input_text,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": timeout or self.timeout,
            "cwd": str(self.command.cwd),
            "env": env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            return subprocess.run(argv, **kwargs)
        except subprocess.TimeoutExpired as exc:
            raise ExporterError("timeout", friendly_error("timeout")) from exc
        except OSError as exc:
            raise ExporterError("executable_missing", f"无法启动 chatlog-keeper：{type(exc).__name__}") from exc

    def receive_once(
        self,
        *,
        source: str,
        account_id: str,
        conversation_type: str,
        conversation_id: str,
        since: int,
        until: int,
    ) -> LoadedInput | None:
        scope = {
            "source": source,
            "account_id": str(account_id),
            "conversation_type": conversation_type,
            "conversation_id": str(conversation_id),
        }
        args = [
            "receive",
            "--once",
            "--request-file",
            "-",
            "--since",
            str(int(since)),
            "--until",
            str(int(until)),
        ]
        proc = self._run(
            args,
            input_text=json.dumps(scope, ensure_ascii=False) + "\n",
            timeout=self.timeout,
        )
        if proc.returncode != 0:
            code, message = _error_from_stderr(proc.stderr or "")
            raise ExporterError(code, friendly_error(code, message))
        stdout = proc.stdout or ""
        lines = [line.strip() for line in stdout.split("\n") if line.strip()]
        if not lines:
            raise ExporterError("invalid_stream", "导出器没有返回任何协议事件")
        events: list[dict[str, Any]] = []
        for line in lines:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ExporterError("invalid_stream", friendly_error("invalid_stream")) from exc
            if not isinstance(obj, dict):
                raise ExporterError("invalid_stream", friendly_error("invalid_stream"))
            events.append(obj)

        # receive --once must explicitly acknowledge this exact time window.
        end = events.pop()
        if (end.get("event") != "window_end" or end.get("source") != source
                or end.get("since") != since or end.get("until") != until
                or end.get("emitted") != len(events)
                or type(end.get("records")) is not int or end["records"] < len(events)):
            raise ExporterError("incomplete_window", friendly_error("incomplete_window"))
        gaps = {}
        gap_reasons = {}
        valid = []
        for event in events:
            row = event.get("record")
            if event.get("event") != "message" or not isinstance(row, dict):
                raise ExporterError("invalid_stream", friendly_error("invalid_stream"))
            if event.get("source") != source or any(
                str(row.get(key, "")) != scope[key]
                for key in ("account_id", "conversation_type", "conversation_id")
            ):
                raise ExporterError("scope_mismatch", friendly_error("scope_mismatch"))
            if (not isinstance(row.get("content"), str) or type(row.get("ts")) not in (int, float)
                    or not since <= row["ts"] <= until):
                raise ExporterError("invalid_record", friendly_error("invalid_record"))
            if "decode_status" in row:
                raise ExporterError("invalid_record", friendly_error("invalid_record"))
            if "notice_gap" in row:
                if (source != "qq" or row["notice_gap"] is not True or row.get("recoverable") is not True
                        or row["content"] or not isinstance(row.get("source_offset"), str) or not row["source_offset"]):
                    raise ExporterError("invalid_record", friendly_error("invalid_record"))
                token = locator(row)
                gaps[token] = int(row["ts"])
                gap_reasons[token] = str(row.get("decode_error_code") or "")
            else:
                valid.append(event)
        if not events:
            return None
        if not gaps:
            return load_input_text(stdout, source_hint=source, source_name="receive.ndjson")
        if not valid:
            return QQInput([], "ndjson", 0, 0, "qq", gaps, gap_reasons)
        text = "\n".join(json.dumps(event, ensure_ascii=False) for event in valid)
        loaded = load_input_text(text, source_hint=source, source_name="receive.ndjson")
        return QQInput(**vars(loaded), gaps=gaps, gap_reasons=gap_reasons)

    def discover(self, source: str, *, timeout: float = 60.0) -> dict[str, Any]:
        """Run chatlog-keeper's metadata-only directory listing."""

        proc = self._run(["directory", "--source", source], timeout=timeout)
        try:
            payload = json.loads(proc.stdout or "")
        except json.JSONDecodeError as exc:
            raise ExporterError("invalid_stream", "directory 返回的不是 JSON") from exc
        if (not isinstance(payload, dict) or payload.get("source") != source
                or not isinstance(payload.get("available"), bool)):
            raise ExporterError("invalid_stream", "directory 返回结构异常")
        # v1 returns 1 together with a well-formed unavailable directory.
        if proc.returncode != (0 if payload["available"] else 1):
            raise ExporterError("invalid_stream", "群目录读取失败")
        return payload

    def extract_key(
        self, source: str, *, method: str = "passive", timeout: float = 900.0
    ) -> tuple[int, str, str]:
        """Run the exporter's explicit one-time key acquisition command."""

        proc = self._run(
            ["extract-key", "--source", source, "--method", method], timeout=timeout
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
