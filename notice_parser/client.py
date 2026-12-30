"""DeepSeek Chat Completions client using only the Python standard library."""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from .config import Settings


class DeepSeekError(RuntimeError):
    """A model call failed; the message is safe to show and never contains a key."""

    code = "ai_error"
    status: int | None = None

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None):
        super().__init__(message)
        if code:
            self.code = code
        if status is not None:
            self.status = status


class DeepSeekAuthError(DeepSeekError):
    code = "ai_auth"


class DeepSeekTruncatedError(DeepSeekError):
    code = "ai_model_output"


@dataclass
class Completion:
    content: str
    model: str = ""
    finish_reason: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    total_tokens: int = 0
    request_id: str | None = None


class _RetryableError(Exception):
    pass


class _APIHTTPError(Exception):
    def __init__(self, status: int, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after


def _usage_int(usage: dict[str, Any], *names: str) -> int:
    for name in names:
        value = usage.get(name)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0
    return 0


def _retry_after_from_headers(headers: Any) -> float | None:
    if headers is None:
        return None
    value = None
    try:
        value = headers.get("Retry-After") or headers.get("retry-after")
    except Exception:  # pragma: no cover - unusual header objects
        return None
    try:
        return min(max(float(value), 0.0), 60.0)
    except (TypeError, ValueError):
        return None


def _provider_label(settings: Settings) -> str:
    try:
        from .providers import get_provider
        return str(get_provider(settings.provider).get("name") or "模型服务")
    except Exception:
        return "模型服务"


def _safe_provider_detail(detail: str, api_key: str) -> str:
    text = " ".join(str(detail or "").split())
    if api_key and api_key in text:
        text = text.replace(api_key, "***")
    return text[:300]


def _classify_http_error(settings: Settings, status: int, detail: str, api_key: str):
    """Map an actual provider response to an actionable kind/message/retryable.

    The provider's own error detail is included (sanitized and bounded) so
    quotas, bad model names and permissions are not collapsed into one
    generic "check the key" message.
    """

    provider = _provider_label(settings)
    text = _safe_provider_detail(detail, api_key)
    low = text.lower()
    if status in {401, 403}:
        kind = "auth"
        message = (
            f"{provider} 鉴权失败（HTTP {status}）：API Key 无效、已过期，"
            "或没有访问该接口/模型的权限。请到「设置 → 模型 API」核对当前供应商的 API Key。"
        )
    elif status == 402:
        kind = "balance"
        message = (
            f"{provider} 账户余额不足（HTTP 402）。请到供应商平台充值，"
            "或切换有余额的供应商后重试。"
        )
    elif status == 429:
        kind = "rate_limit"
        message = (
            f"{provider} 请求频率受限或配额不足（HTTP 429）。"
            "请稍后重试，或查看供应商的速率与配额设置。"
        )
    elif status == 400:
        kind = "request"
        if any(word in low for word in ("context", "max_tokens", "too long", "too many tokens")):
            message = f"{provider} 请求参数有误（HTTP 400）：输入可能超过上下文限制，或 max_tokens 设置不合适。"
        elif "model" in low or "模型" in text:
            message = f"{provider} 请求参数有误（HTTP 400）：模型名或模型配置可能不正确。"
        else:
            message = f"{provider} 请求参数有误（HTTP 400）：请检查模型名、Base URL、请求参数或输入长度。"
    elif status == 404:
        kind = "not_found"
        if "model" in low or "模型" in text:
            message = f"{provider} 模型不存在或当前账户不可用（HTTP 404）：请核对模型名是否在该供应商可用。"
        else:
            message = f"{provider} 接口地址不存在（HTTP 404）：请检查 Base URL（例如是否缺少 /v1）。"
    elif 500 <= status <= 599:
        kind = "upstream"
        message = f"{provider} 模型服务暂时异常（HTTP {status}）：供应商服务端故障或过载，请稍后重试。"
    else:
        kind = "http_error"
        message = f"{provider} 模型请求失败（HTTP {status}）：请检查模型和网络配置。"
    if text:
        message += f" 服务返回：{text}"
    retryable = status in {408, 409, 425, 429} or 500 <= status <= 599
    return kind, message, retryable


class DeepSeekClient:
    """Call DeepSeek's OpenAI-compatible Chat Completions endpoint.

    JSON Output (``response_format={"type": "json_object"}``) and non-thinking
    mode are used for cheaper, structured extraction. The API key is sent only
    in the Authorization header and is never logged.
    """

    def __init__(self, settings: Settings, *, sleep: Callable[[float], None] = time.sleep):
        self.settings = settings
        self._sleep = sleep
        self._direct_after_proxy_failure = False
        self.deadline = None

    def remaining(self):
        if self.deadline is None:
            return self.settings.timeout_s
        left = self.deadline-time.monotonic()
        if left<=0:
            raise TimeoutError("同步时间预算已用完")
        return min(left,self.settings.timeout_s)

    def delay(self,seconds):
        self._sleep(min(seconds,self.remaining()) if self.deadline is not None else seconds)

    def _endpoint(self) -> str:
        base = self.settings.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def _post(self, api_key: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        url = self._endpoint()
        headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "notice-parser/0.1",
        }

        def new_request() -> urllib.request.Request:
            # A failed proxy attempt mutates the Request (set_proxy), so the
            # direct fallback must use a fresh object, not the poisoned one.
            return urllib.request.Request(
                url, data=body, method="POST", headers=dict(headers)
            )

        request = new_request()
        try:
            if self._direct_after_proxy_failure:
                raw = self._open_direct(request)
            else:
                try:
                    with urllib.request.urlopen(request, timeout=self.remaining()) as response:
                        raw = response.read()
                except urllib.error.HTTPError:
                    raise
                except urllib.error.URLError:
                    # Windows may still have an enabled system proxy whose
                    # local port is no longer listening (e.g. after reboot).
                    # curl/direct IPv6 works fine in that state; retry direct
                    # and remember it for the rest of this client's calls.
                    raw = self._open_direct(new_request())
                    self._direct_after_proxy_failure = True
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                raw_error = exc.read(4096)
                if raw_error:
                    payload_error = json.loads(raw_error.decode("utf-8", "replace"))
                    error = payload_error.get("error") if isinstance(payload_error, dict) else None
                    if isinstance(error, dict):
                        detail = str(error.get("message") or error.get("type") or "")
            except (OSError, ValueError, AttributeError):
                pass
            if api_key:
                detail = detail.replace(api_key, "***")
            detail = " ".join(detail.split())[:300]
            raise _APIHTTPError(
                exc.code,
                detail or f"HTTP {exc.code} {getattr(exc, 'reason', '')}".strip(),
                _retry_after_from_headers(exc.headers),
            ) from exc
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _RetryableError("DeepSeek 响应不是合法 JSON") from exc
        if not isinstance(decoded, dict):
            raise _RetryableError("DeepSeek 响应结构异常")
        return decoded

    def _open_direct(self, request: urllib.request.Request) -> bytes:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=self.remaining()) as response:
            return response.read()

    def complete(self, system_prompt: str, user_prompt: str) -> Completion:
        # Keep one immutable settings reference across authentication and all retries.
        from copy import copy
        return copy(self)._complete_snapshot(system_prompt, user_prompt)

    def _complete_snapshot(self, system_prompt: str, user_prompt: str) -> Completion:
        api_key = self.settings.require_api_key()
        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": self.settings.max_tokens,
            "temperature": self.settings.temperature,
            "thinking": {"type": self.settings.thinking},
        }
        max_attempts = self.settings.max_retries + 1
        last_problem = ""
        last_code = "ai_error"
        last_status: int | None = None

        for attempt in range(max_attempts):
            self.remaining()
            try:
                data = self._post(api_key, payload)
                choices = data.get("choices") or []
                if not isinstance(choices, list) or not choices:
                    raise DeepSeekError("DeepSeek 返回了空的 choices")
                choice = choices[0] if isinstance(choices[0], dict) else {}
                finish_reason = str(choice.get("finish_reason") or "")
                message = choice.get("message") or {}
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, list):
                    content = "".join(
                        str(part.get("text", "")) if isinstance(part, dict) else str(part)
                        for part in content
                    )
                if finish_reason == "length":
                    raise DeepSeekTruncatedError(
                        "DeepSeek 输出被 max_tokens 截断；请调小批次或调大 DEEPSEEK_MAX_TOKENS"
                    )
                if finish_reason == "content_filter":
                    raise DeepSeekError("DeepSeek 内容过滤拦截了本次输出")
                if not isinstance(content, str) or not content.strip():
                    raise _RetryableError("DeepSeek 返回了空内容（JSON 可能无法生成）")
                usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                return Completion(
                    content=content,
                    model=str(data.get("model") or self.settings.model),
                    finish_reason=finish_reason or "stop",
                    prompt_tokens=_usage_int(usage, "prompt_tokens"),
                    completion_tokens=_usage_int(usage, "completion_tokens"),
                    prompt_cache_hit_tokens=_usage_int(
                        usage, "prompt_cache_hit_tokens", "cached_tokens"
                    ),
                    total_tokens=_usage_int(usage, "total_tokens"),
                    request_id=str(data.get("id") or "") or None,
                )
            except DeepSeekTruncatedError:
                raise
            except DeepSeekAuthError:
                raise
            except DeepSeekError:
                raise
            except _APIHTTPError as exc:
                kind, message, retryable = _classify_http_error(
                    self.settings, exc.status, exc.message, api_key
                )
                code = "ai_auth" if kind == "auth" else "ai_" + kind
                if kind == "auth":
                    raise DeepSeekAuthError(message, status=exc.status) from exc
                if not retryable:
                    raise DeepSeekError(message, code=code, status=exc.status) from exc
                last_problem, last_code, last_status = message, code, exc.status
                if attempt >= max_attempts - 1:
                    break
                delay = exc.retry_after
                if delay is None:
                    delay = min(30.0, float(2**attempt)) + 0.15 * (attempt + 1)
                self.delay(min(60.0, max(0.0, delay)))
            except _RetryableError as exc:
                last_problem = str(exc)
                last_code = "ai_model_output"
                if attempt >= max_attempts - 1:
                    break
                self.delay(min(30.0, float(2**attempt)) + 0.15 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as exc:
                provider = _provider_label(self.settings)
                if isinstance(exc, (TimeoutError, socket.timeout)):
                    last_problem, last_code = f"{provider} 请求超时，请检查网络或稍后重试。", "ai_timeout"
                else:
                    last_problem, last_code = (
                        f"无法连接{provider}（网络异常）。请检查网络连接、代理设置和 Base URL。",
                        "ai_network",
                    )
                last_status = None
                if attempt >= max_attempts - 1:
                    break
                self.delay(min(30.0, float(2**attempt)) + 0.15 * (attempt + 1))
            except OSError as exc:
                last_problem, last_code, last_status = (
                    "无法连接模型服务（网络异常）。请检查网络连接、代理设置和 Base URL。",
                    "ai_network", None,
                )
                if attempt >= max_attempts - 1:
                    break
                self.delay(min(30.0, float(2**attempt)) + 0.15 * (attempt + 1))

        suffix = f" 已重试 {self.settings.max_retries} 次。" if self.settings.max_retries else ""
        raise DeepSeekError(
            f"{last_problem}{suffix}" if last_problem else "模型请求失败（重试后仍无响应）",
            code=last_code, status=last_status,
        )
