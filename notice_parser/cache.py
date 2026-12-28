"""Local, opt-in cache for model responses, keyed by the full prompt hash."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class ResponseCache:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)

    @staticmethod
    def make_key(
        *,
        model: str,
        prompt_version: str,
        system_prompt: str,
        user_prompt: str,
    ) -> str:
        h = hashlib.sha256()
        for part in (model, prompt_version, system_prompt, user_prompt):
            h.update(part.encode("utf-8"))
            h.update(b"\x1f")
        return h.hexdigest()

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> dict[str, Any] | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError:
            return None
        except (UnicodeError,json.JSONDecodeError):
            data=None
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            from uuid import uuid4
            try:
                path.replace(path.with_suffix("."+uuid4().hex+".invalid"))
            except OSError:
                pass
            return None
        return data

    def put(self, key: str, *, completion: Any) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = {
            "content": completion.content,
            "model": completion.model,
            "finish_reason": completion.finish_reason,
        }
        tmp = self._path(key).with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._path(key))

