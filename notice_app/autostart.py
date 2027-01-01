"""Windows per-user logon task management for the background daemon."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from .paths import PROJECT_ROOT, resource_root, is_frozen


TASK_NAME = "NoticeAssistant"
SCRIPTS = resource_root() / "scripts"
DATA_DIR = PROJECT_ROOT / "data"
MARKER = DATA_DIR / "autostart-installed.json"


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def query_task(task_name: str = TASK_NAME) -> dict[str, Any]:
    if os.name != "nt":
        return {"installed": False, "error": "autostart only supported on Windows"}
    script = SCRIPTS / "query_autostart.ps1"
    if not script.exists():
        return {"installed": False, "error": "query_autostart.ps1 missing"}
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-TaskName",
                task_name,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=_no_window(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"installed": False, "error": type(exc).__name__}
    for line in reversed([line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return {"installed": False, "error": (proc.stderr or "").strip()[:200]}


STATE_LABELS = {"Ready": "已就绪", "Running": "运行中", "Disabled": "已禁用"}


def _read_marker() -> dict[str, Any] | None:
    try:
        data = json.loads(MARKER.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_marker(task_name: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MARKER.write_text(
        json.dumps(
            {
                "task_name": task_name,
                "registered_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "method": "windows-logon-scheduled-task",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _clear_marker() -> None:
    try:
        MARKER.unlink()
    except FileNotFoundError:
        pass


def autostart_info(task_name: str = TASK_NAME) -> dict[str, Any]:
    raw = query_task(task_name)
    installed = bool(raw.get("installed"))
    info: dict[str, Any] = {
        "installed": installed,
        "task_name": task_name,
        "state": raw.get("state"),
    }
    if installed:
        state = str(raw.get("state") or "")
        info["detail"] = f"任务状态：{STATE_LABELS.get(state, state or '未知')}。"
        if raw.get("last_run"):
            info["last_run"] = raw.get("last_run")
        if raw.get("last_result") not in (None, 0, 267009):
            info["detail"] += f" 最近一次退出码 {raw.get('last_result')}。"
    elif raw.get("error"):
        info["detail"] = f"查询失败：{raw['error']}"
    if not installed:
        marker = _read_marker()
        if marker and marker.get("task_name") == task_name:
            info.update(
                {
                    "installed": True,
                    "state": "registered",
                    "detail": "安装时已登记为登录后自启；当前进程无法查询任务的实时状态。",
                }
            )
        elif raw.get("error"):
            info["detail"] = f"查询失败：{raw['error']}"
    return info


def _pythonw_executable() -> Path:
    if is_frozen():
        return Path(sys.executable)
    venv_pythonw = Path(sys.executable).with_name("pythonw.exe")
    return venv_pythonw if venv_pythonw.exists() else Path(sys.executable)


def enable_autostart(
    *, task_name: str = TASK_NAME, delay_seconds: int = 25, project_root: str | Path | None = None
) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "开机自启目前只支持 Windows"
    root = Path(project_root) if project_root else PROJECT_ROOT
    pythonw = _pythonw_executable()
    script = SCRIPTS / "install_autostart.ps1"
    if not script.exists():
        return False, f"缺少安装脚本：{script.name}"
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-Pythonw",
                str(pythonw),
                "-ProjectRoot",
                str(root),
                "-TaskName",
                task_name,
                "-DelaySeconds",
                str(delay_seconds),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
            creationflags=_no_window(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"无法运行安装脚本：{type(exc).__name__}"
    message = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if proc.returncode == 0:
        _write_marker(task_name)
    return proc.returncode == 0, message[:1500]


def disable_autostart(*, task_name: str = TASK_NAME) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "开机自启目前只支持 Windows"
    script = SCRIPTS / "uninstall_autostart.ps1"
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-TaskName",
                task_name,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=_no_window(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"无法运行卸载脚本：{type(exc).__name__}"
    message = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if proc.returncode == 0:
        _clear_marker()
    return proc.returncode == 0, message[:1500]
