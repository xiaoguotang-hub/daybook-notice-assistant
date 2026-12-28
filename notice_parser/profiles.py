"""User profile loading and prompt-safe projection."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .models import NormalizedMessage


class ProfileError(ValueError):
    """Invalid or missing profile."""


PROMPT_KEYS = (
    "name",
    "aliases",
    "grade",
    "college",
    "major",
    "class_name",
    "roles",
    "organizations",
    "courses",
    "registered_events",
    "interests",
    "notes",
)


def load_profile(path: str | Path) -> dict[str, Any]:
    p = Path(path).expanduser()
    if not p.exists():
        raise ProfileError(
            f"用户档案不存在：{p}。请复制 config/profile.example.json 为 "
            "config/profile.json 后填写；没有档案时无法可靠判断‘与我有关’。"
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ProfileError(f"用户档案不是合法 JSON：{p}（{exc}）") from exc
    if not isinstance(data, dict):
        raise ProfileError("用户档案顶层必须是 JSON 对象")
    groups = data.get("groups", {})
    if not isinstance(groups, dict):
        raise ProfileError("profile.groups 必须是对象，键可以是群 ID 或唯一的群名片段")
    return data


def validate_profile_data(data: Any) -> dict[str, Any]:
    """Validate an imported profile before it can become the local profile file."""
    if not isinstance(data, dict):
        raise ProfileError("用户档案顶层必须是 JSON 对象")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ProfileError("用户档案必须包含非空的 name（你的称呼）")
    if len(name.strip()) > 80:
        raise ProfileError("用户档案 name 过长（最多 80 个字符）")
    groups = data.get("groups", {})
    if not isinstance(groups, dict):
        raise ProfileError("profile.groups 必须是对象，键可以是群 ID 或唯一的群名片段")
    for key, value in groups.items():
        if not isinstance(key, str) or not key.strip():
            raise ProfileError("profile.groups 的每个键必须是非空字符串")
        if not isinstance(value, dict):
            raise ProfileError("profile.groups 的每个值必须是对象")
    return data


def save_profile(path: str | Path, data: Any) -> Path:
    """Atomically save a validated profile; keep the previous file as .bak."""
    data = validate_profile_data(data)
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".profile-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if p.exists():
            (p.with_name(p.name + ".bak")).write_bytes(p.read_bytes())
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return p


def _find_group_context(profile: dict[str, Any], message: NormalizedMessage) -> dict[str, Any] | None:
    groups = profile.get("groups")
    if not isinstance(groups, dict):
        return None
    targets = [message.conversation_id, message.conversation_name]
    for key, value in groups.items():
        if not isinstance(value, dict) or not isinstance(key, str):
            continue
        if key == message.conversation_id or key == message.conversation_name:
            return value
    for key, value in groups.items():
        if not isinstance(value, dict) or not isinstance(key, str):
            continue
        if len(key) >= 3 and any(key.lower() in target.lower() for target in targets if target):
            return value
    return None


def profile_for_prompt(
    profile: dict[str, Any],
    message: NormalizedMessage,
    *,
    fallback_name: str = "未命名群聊",
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Return (facts, group_context, safe conversation name).

    Account IDs, raw group IDs and the groups mapping itself are deliberately not
    sent to the model. Only the matching group's display context is included.
    """

    facts = {key: profile[key] for key in PROMPT_KEYS if profile.get(key) not in (None, "", [])}
    group_context = _find_group_context(profile, message) or {}
    safe_context = {
        key: group_context[key]
        for key in ("name", "my_role", "notes")
        if group_context.get(key)
    }
    local_name = (message.conversation_name or "").strip()
    safe_name = (
        str(safe_context.get("name") or "")
        or (local_name if local_name and local_name != message.conversation_id else "")
        or fallback_name
    )
    return facts, safe_context, safe_name
