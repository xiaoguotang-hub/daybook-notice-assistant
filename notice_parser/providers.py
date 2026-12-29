"""OpenAI-compatible provider presets and model discovery (no secrets stored)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class ProviderError(ValueError):
    """A user-actionable provider/model lookup problem."""


PROVIDERS: tuple[dict[str, str], ...] = (
    {"id": "deepseek", "name": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
     "note": "DeepSeek 官方 OpenAI 兼容接口"},
    {"id": "openai", "name": "OpenAI", "base_url": "https://api.openai.com/v1",
     "note": "OpenAI 官方 API"},
    {"id": "qwen", "name": "通义千问（阿里云百炼）", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "note": "阿里云百炼 OpenAI 兼容模式"},
    {"id": "kimi", "name": "Kimi（月之暗面）", "base_url": "https://api.moonshot.cn/v1",
     "note": "月之暗面 OpenAI 兼容接口"},
    {"id": "zhipu", "name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4",
     "note": "智谱开放平台 OpenAI 兼容接口"},
    {"id": "siliconflow", "name": "硅基流动 SiliconFlow", "base_url": "https://api.siliconflow.cn/v1",
     "note": "硅基流动 OpenAI 兼容接口"},
    {"id": "openrouter", "name": "OpenRouter", "base_url": "https://openrouter.ai/api/v1",
     "note": "OpenRouter OpenAI 兼容接口"},
    {"id": "custom", "name": "自定义 OpenAI 兼容接口", "base_url": "",
     "note": "自行填写 base_url 与 API Key（例如自建网关或本地模型）"},
)


PROVIDER_API_KEY_URLS = {'deepseek': 'https://platform.deepseek.com/api_keys', 'openai': 'https://platform.openai.com/api-keys', 'qwen': 'https://bailian.console.aliyun.com/?apiKey=1#/api-key', 'kimi': 'https://platform.moonshot.cn/console/api-keys', 'zhipu': 'https://open.bigmodel.cn/usercenter/apikeys', 'siliconflow': 'https://cloud.siliconflow.cn/account/ak', 'openrouter': 'https://openrouter.ai/keys', 'custom': ''}


def provider_options() -> list[dict[str, str]]:
    return [{**item, 'api_key_url': PROVIDER_API_KEY_URLS.get(item['id'], '')} for item in PROVIDERS]


def get_provider(provider_id: str) -> dict[str, str]:
    for item in PROVIDERS:
        if item["id"] == provider_id:
            return item
    raise ProviderError("未知的模型供应商，请重新选择")


def normalize_base_url(value: Any) -> str:
    raw = str(value or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ProviderError("base_url 必须是 http:// 或 https:// 开头的完整地址")
    if parsed.username or parsed.password:
        raise ProviderError("base_url 不要包含用户名或密码")
    if parsed.query or parsed.fragment:
        raise ProviderError("base_url 不要带查询参数或 # 片段")
    return raw


def models_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    suffix = "/chat/completions"
    if base.endswith(suffix):
        base = base[: -len(suffix)]
    return base.rstrip("/") + "/models"


def _model_ids(payload: Any) -> list[str]:
    if isinstance(payload, dict):
        rows = payload.get("data")
        if rows is None:
            rows = payload.get("models")
    else:
        rows = payload
    if not isinstance(rows, list):
        return []
    ids: list[str] = []
    for row in rows:
        if isinstance(row, str):
            value = row
        elif isinstance(row, dict):
            value = row.get("id") or row.get("name") or row.get("model")
        else:
            value = None
        value = str(value or "").strip()
        if value:
            ids.append(value)
    return list(dict.fromkeys(ids))


def list_provider_models(base_url: str, api_key: str, timeout: float = 20.0) -> list[str]:
    base = normalize_base_url(base_url)
    if not str(api_key or "").strip():
        raise ProviderError("请先填写 API Key")
    request = urllib.request.Request(
        models_url(base),
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "Accept": "application/json",
            "User-Agent": "notice-parser/0.1",
        },
        method="GET",
    )
    try:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError:
            # Windows can retain a configured proxy after its local port stops.
            direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with direct.open(request, timeout=timeout) as response:
                raw = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ProviderError("API Key 被拒绝，请检查是否复制完整、是否有权限") from exc
        if exc.code == 404:
            raise ProviderError("这个 base_url 没有提供 /models 接口；可以改为手动填写模型名") from exc
        if exc.code == 429:
            raise ProviderError("服务繁忙或额度不足（HTTP 429），请稍后再试") from exc
        raise ProviderError(f"获取模型列表失败（HTTP {exc.code}）") from exc
    except (TimeoutError, OSError) as exc:
        raise ProviderError("连接超时或网络不可用，请检查 base_url、网络或代理") from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProviderError("模型列表响应不是合法 JSON，请确认这个接口支持 /models") from exc
    ids = _model_ids(payload)
    if not ids:
        raise ProviderError("这个接口没有返回任何模型；可以改为手动填写模型名")
    return sorted(ids, key=str.casefold)[:300]


_BALANCE_PATHS = {
    "deepseek": "/user/balance",
    "openrouter": "/credits",
    "siliconflow": "/user/info",
    "kimi": "/users/me/balance",
}


def _balance_json(url: str, api_key: str, timeout: float):
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "Accept": "application/json",
            "User-Agent": "notice-parser/0.1",
        },
        method="GET",
    )
    try:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.URLError:
            direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with direct.open(request, timeout=timeout) as response:
                raw = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ProviderError("API Key 被拒绝，无法查询余额") from exc
        if exc.code == 404:
            raise ProviderError("这个供应商/地址没有提供余额查询接口") from exc
        raise ProviderError(f"查询余额失败（HTTP {exc.code}）") from exc
    except urllib.error.URLError as exc:
        raise ProviderError("查询余额失败：无法连接供应商") from exc
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ProviderError("余额接口返回了无法识别的内容") from exc


def fetch_provider_balance(provider_id: str, base_url: str, api_key: str, timeout: float = 15.0) -> dict:
    """Query a provider's own balance API when one is publicly available.

    Returns {supported, amount, currency, display}; unsupported providers are
    reported cleanly (not every OpenAI-compatible vendor exposes balance).
    """
    provider_id = str(provider_id or "")
    path = _BALANCE_PATHS.get(provider_id)
    if not path:
        return {"supported": False, "message": "该供应商暂不支持余额查询"}
    if not str(api_key or "").strip():
        raise ProviderError("未配置 API Key，无法查询余额")
    base = normalize_base_url(base_url).rstrip("/")
    payload = _balance_json(base + path, str(api_key).strip(), timeout)
    amount = currency = None
    if provider_id == "deepseek":
        rows = payload.get("balance_infos") if isinstance(payload, dict) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            row = rows[0]
            amount = row.get("total_balance")
            currency = row.get("currency") or "CNY"
    elif provider_id == "openrouter":
        row = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(row, dict):
            try:
                amount = round(float(row.get("total_credits") or 0) - float(row.get("total_usage") or 0), 6)
            except (TypeError, ValueError):
                amount = None
            currency = "USD"
    elif provider_id == "siliconflow":
        row = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(row, dict):
            amount = row.get("totalBalance") or row.get("total_balance") or row.get("balance") or row.get("chargeBalance")
            currency = "CNY"
    elif provider_id == "kimi":
        row = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(row, dict):
            amount = row.get("available_balance") or row.get("balance")
            currency = "CNY"
    if amount is None:
        raise ProviderError("无法从余额接口解析出金额")
    try:
        number = float(amount)
    except (TypeError, ValueError) as exc:
        raise ProviderError("余额接口返回的金额格式异常") from exc
    text = f"{number:.2f}"
    symbol = "¥" if currency == "CNY" else ("$" if currency == "USD" else "")
    display = f"{symbol}{text}" if symbol else f"{text} {currency}"
    return {"supported": True, "amount": text, "currency": currency, "display": display}
