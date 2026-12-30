"""Persistent preferences for the native DAYBOOK shell (close/tray behavior).

The desktop shell and the local settings page both read this small JSON file.
Unknown or corrupt values are treated as defaults rather than crashing startup.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .paths import PROJECT_ROOT

PREFS_PATH = PROJECT_ROOT / "config" / "desktop-preferences.json"
DEFAULT: dict[str, Any] = {"close_action": "ask", "show_tray": True}
CLOSE_ACTIONS = ("ask", "tray", "exit")
ALLOWED = {"close_action", "show_tray"}
_LOCK = threading.Lock()


def _target(path: str | Path | None) -> Path:
    return Path(path) if path is not None else PREFS_PATH


def load_preferences(path: str | Path | None = None) -> dict[str, Any]:
    target = _target(path)
    result = dict(DEFAULT)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return result
    if not isinstance(raw, dict):
        return result
    if raw.get("close_action") in CLOSE_ACTIONS:
        result["close_action"] = raw["close_action"]
    if isinstance(raw.get("show_tray"), bool):
        result["show_tray"] = raw["show_tray"]
    return result


def save_preferences(updates: dict[str, Any], path: str | Path | None = None) -> dict[str, Any]:
    unknown = set(updates) - ALLOWED
    if unknown:
        raise ValueError("unknown desktop preference")
    if "close_action" in updates and updates["close_action"] not in CLOSE_ACTIONS:
        raise ValueError("invalid close_action")
    if "show_tray" in updates and not isinstance(updates["show_tray"], bool):
        raise ValueError("show_tray must be boolean")
    target = _target(path)
    with _LOCK:
        saved = load_preferences(target)
        saved.update(updates)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(target.suffix + ".tmp")
        temp.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, target)
    return saved
