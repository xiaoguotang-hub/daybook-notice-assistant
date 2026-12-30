"""Local multi-provider registry for the 模型 API settings."""
from __future__ import annotations

import json
import re
import secrets
from typing import Any

from notice_parser.providers import ProviderError, get_provider, normalize_base_url

META_KEY = "llm_provider_profiles"
VERSION = 1
MAX_PROFILES = 20
_KEY_RE = re.compile(r"[A-Za-z0-9._-]{10,300}")
_MODEL_RE = re.compile(r"[A-Za-z0-9._:/-]{1,80}")


def _public(profile: dict[str, Any], active: str) -> dict[str, Any]:
    return {
        "id": profile["id"],
        "name": profile["name"],
        "preset": profile["preset"],
        "base_url": profile["base_url"],
        "model": profile["model"],
        "api_key_configured": bool(profile.get("api_key")),
        "active": profile["id"] == active,
    }


def _seed(settings) -> dict[str, Any]:
    api_key = str(getattr(settings, "api_key", "") or "")
    if not api_key:
        # A fresh install has no provider card until the user adds one (or a
        # real legacy .env API key is present).
        return {"version": VERSION, "profiles": [], "active": ""}
    provider = str(getattr(settings, "provider", "") or "deepseek")
    try:
        info = get_provider(provider)
        base = settings.base_url or info["base_url"]
        name = info["name"]
    except ProviderError:
        provider = "custom"
        base = settings.base_url or ""
        name = "自定义供应商"
    profile = {
        "id": "default",
        "name": name,
        "preset": provider,
        "base_url": base,
        "model": settings.model,
        "api_key": api_key,
    }
    return {"version": VERSION, "profiles": [profile], "active": "default"}


def load(store, settings) -> dict[str, Any]:
    """Load the registry, seeding it from the legacy single settings on first use."""

    raw = store.get_meta(META_KEY)
    data = None
    if raw:
        try:
            candidate = json.loads(raw)
            if (
                isinstance(candidate, dict)
                and isinstance(candidate.get("profiles"), list)
                and all(isinstance(p, dict) and p.get("id") for p in candidate["profiles"])
            ):
                data = candidate
        except (TypeError, ValueError):
            data = None
    if data is None:
        data = _seed(settings)
        _write(store, data)
    if data.get("active") not in {p["id"] for p in data["profiles"]}:
        data["active"] = data["profiles"][0]["id"] if data["profiles"] else ""
    return data


def _write(store, data: dict[str, Any]) -> None:
    store.set_meta(META_KEY, json.dumps(data, ensure_ascii=False))


def directory(store, settings) -> tuple[list[dict[str, Any]], str]:
    data = load(store, settings)
    active = data["active"]
    return [_public(p, active) for p in data["profiles"]], active


def same_endpoint(profile, preset, base):
    return (profile.get("preset") == preset
            and str(profile.get("base_url") or "").rstrip("/") == base.rstrip("/"))


def _clean_name(value: Any) -> str:
    name = str(value or "").strip()
    if not name:
        raise ProviderError("请填写供应商名称")
    if len(name) > 50 or "\n" in name or "\r" in name:
        raise ProviderError("供应商名称最多 50 个字符，且不能换行")
    return name


def _clean_model(value: Any) -> str:
    model = str(value or "").strip()
    if not model:
        raise ProviderError("请填写模型名")
    if not _MODEL_RE.fullmatch(model):
        raise ProviderError("模型名格式不对")
    return model


def _clean_key(value: Any) -> str:
    key = str(value or "").strip()
    if key and not _KEY_RE.fullmatch(key):
        raise ProviderError("API Key 格式看起来不对（请只粘贴 Key 本身，不要含空格或说明）")
    return key


def save(store, settings, payload: dict[str, Any]) -> dict[str, Any]:
    """Create/update one provider; returns {created, profile, profiles, active}."""

    data = load(store, settings)
    pid = str(payload.get("id") or "").strip()
    existing = next((p for p in data["profiles"] if p["id"] == pid), None)
    if pid and existing is None:
        raise ProviderError("要编辑的供应商不存在，请刷新后重试")
    if not existing and len(data["profiles"]) >= MAX_PROFILES:
        raise ProviderError(f"最多保存 {MAX_PROFILES} 个供应商")
    preset = str(
        payload.get("preset")
        or (existing or {}).get("preset")
        or "custom"
    ).strip()
    info = get_provider(preset)
    name = _clean_name(payload.get("name") if payload.get("name") is not None else (existing or {}).get("name") or info["name"])
    if preset == "custom":
        base = normalize_base_url(payload.get("base_url") if payload.get("base_url") is not None else (existing or {}).get("base_url") or "")
    else:
        base = info["base_url"]
    model = _clean_model(payload.get("model") if payload.get("model") is not None else (existing or {}).get("model") or "")
    raw_key = payload.get("api_key")
    key = _clean_key(raw_key) if raw_key is not None else str((existing or {}).get("api_key") or "")
    if existing and not same_endpoint(existing, preset, base) and (not key or key == existing.get("api_key")):
        raise ProviderError("切换供应商或接口地址后，请重新配置对应的 API Key")
    if not existing and not key:
        raise ProviderError("请填写 API Key")
    created = existing is None
    if created:
        pid = "p_" + secrets.token_hex(4)
        while any(p["id"] == pid for p in data["profiles"]):
            pid = "p_" + secrets.token_hex(4)
        profile = {"id": pid, "name": name, "preset": preset, "base_url": base, "model": model, "api_key": key}
        data["profiles"].append(profile)
    else:
        existing.update(name=name, preset=preset, base_url=base, model=model, api_key=key)
        profile = existing
    _write(store, data)
    active = data["active"]
    return {
        "created": created,
        "profile": _public(profile, active),
        "profiles": [_public(p, active) for p in data["profiles"]],
        "active": active,
    }


def activate(store, settings, profile_id: str) -> dict[str, Any]:
    data = load(store, settings)
    profile = next((p for p in data["profiles"] if p["id"] == profile_id), None)
    if profile is None:
        raise ProviderError("供应商不存在，请刷新后重试")
    if not profile.get("api_key"):
        raise ProviderError("该供应商还没有配置 API Key，请先编辑")
    data["active"] = profile["id"]
    _write(store, data)
    return profile


def remove(store, settings, profile_id: str) -> None:
    data = load(store, settings)
    if data["active"] == profile_id:
        raise ProviderError("当前正在使用的供应商不能删除，请先切换到其它供应商")
    before = len(data["profiles"])
    data["profiles"] = [p for p in data["profiles"] if p["id"] != profile_id]
    if len(data["profiles"]) == before:
        raise ProviderError("供应商不存在，请刷新后重试")
    _write(store, data)


def remember_active_settings(store, settings) -> None:
    """Keep the active registry entry in sync after the legacy /api/settings/model."""

    data = load(store, settings)
    profile = next((p for p in data["profiles"] if p["id"] == data["active"]), None)
    if profile is None:
        return
    profile.update(
        preset=settings.provider, base_url=settings.base_url, model=settings.model,
        api_key=settings.api_key or "",
    )
    _write(store, data)
