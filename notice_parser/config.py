"""Runtime settings. Secrets come from the environment or local .env only."""
from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    """User-actionable configuration problem."""


@dataclass(frozen=True)
class Settings:
    api_key: str | None
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    thinking: str = "disabled"
    max_tokens: int = 8192
    timeout_s: float = 120.0
    max_retries: int = 3
    temperature: float = 0.1
    cache_dir: Path = Path(".cache/notice_parser")
    cache_enabled: bool = True
    provider: str = "deepseek"

    @classmethod
    def from_env(cls) -> "Settings":
        def _int(name: str, default: int, minimum: int) -> int:
            raw = os.environ.get(name, "").strip()
            if not raw:
                return default
            try:
                value = int(raw)
            except ValueError as exc:
                raise ConfigError(f"{name} 必须是整数") from exc
            if value < minimum:
                raise ConfigError(f"{name} 必须 >= {minimum}")
            if name == "DEEPSEEK_MAX_RETRIES" and value > 6:
                raise ConfigError("DEEPSEEK_MAX_RETRIES 不应超过 6")
            return value

        def _float(name: str, default: float, minimum: float) -> float:
            raw = os.environ.get(name, "").strip()
            if not raw:
                return default
            try:
                value = float(raw)
            except ValueError as exc:
                raise ConfigError(f"{name} 必须是数字") from exc
            if value < minimum:
                raise ConfigError(f"{name} 必须 >= {minimum}")
            if not math.isfinite(value) or value > {"DEEPSEEK_TIMEOUT_SECONDS":300,"DEEPSEEK_TEMPERATURE":2}.get(name, 1e6):
                raise ConfigError(f"{name} 超出范围")
            return value

        thinking = os.environ.get("DEEPSEEK_THINKING", "disabled").strip().lower()
        if thinking not in {"disabled", "enabled"}:
            raise ConfigError("DEEPSEEK_THINKING 只能是 disabled 或 enabled")

        cache_dir = Path(
            os.environ.get("NOTICE_PARSER_CACHE_DIR", ".cache/notice_parser")
        ).expanduser()

        # Prefer a project-specific variable: a shared shell may already export
        # a generic DEEPSEEK_API_KEY for another tool. The generic name remains
        # a fallback for users who already manage keys that way.
        api_key = (
            os.environ.get("NOTICE_PARSER_DEEPSEEK_API_KEY")
            or os.environ.get("DEEPSEEK_API_KEY")
            or ""
        ).strip()
        if len(api_key) >= 2 and api_key[0] == api_key[-1] and api_key[0] in "\"'":
            api_key = api_key[1:-1].strip()
        api_key = api_key or None

        return cls(
            api_key=api_key,
            base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
            or "https://api.deepseek.com",
            model=os.environ.get("DEEPSEEK_MODEL", "deepseek-flash").strip()
            or "deepseek-flash",
            thinking=thinking,
            max_tokens=_int("DEEPSEEK_MAX_TOKENS", 8192, 256),
            timeout_s=_float("DEEPSEEK_TIMEOUT_SECONDS", 120.0, 5.0),
            max_retries=_int("DEEPSEEK_MAX_RETRIES", 3, 0),
            temperature=_float("DEEPSEEK_TEMPERATURE", 0.1, 0.0),
            cache_dir=cache_dir,
            cache_enabled=os.environ.get("NOTICE_PARSER_CACHE", "1").strip().lower()
            not in {"0", "false", "no", "off"},
            provider=os.environ.get("NOTICE_PARSER_PROVIDER", "deepseek").strip() or "deepseek",
        )

    def require_api_key(self) -> str:
        if not self.api_key:
            raise ConfigError(
                "未配置 API Key。请在网页「设置 → 模型 API」填写，或在 .env 中填写 "
                "NOTICE_PARSER_DEEPSEEK_API_KEY（也兼容 DEEPSEEK_API_KEY）；不要写进源码、截图或聊天日志。"
            )
        return self.api_key


def env_file_path(path: str | Path | None) -> Path | None:
    if path is None:
        candidate = Path.cwd() / ".env"
        return candidate if candidate.exists() else None
    p = Path(path).expanduser()
    if not p.exists():
        raise ConfigError(f"环境文件不存在：{p}")
    return p


def save_env_updates(path: str | Path, updates: dict[str, str]) -> Path:
    """Atomically set/append bare KEY=value lines in a local .env file.

    Comments, unrelated settings and ordering are preserved. Callers validate
    values (no newlines, expected token shape) before passing them here.
    """
    p = Path(path).expanduser()
    old = ""
    if p.exists():
        old = p.read_text(encoding="utf-8")
    lines = old.splitlines()
    remaining = dict(updates)
    out: list[str] = []
    for line in lines:
        stripped = line.lstrip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                out.append(f"{key}={remaining.pop(key)}")
                continue
        out.append(line)
    for key, value in remaining.items():
        out.append(f"{key}={value}")
    text = "\n".join(out).rstrip("\n") + "\n"
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return p
