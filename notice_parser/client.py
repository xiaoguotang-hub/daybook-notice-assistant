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


class DeepSeekAuthError(DeepSeekError):
    pass


class DeepSeekTruncatedError(DeepSeekError):
    pass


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
                if exc.status in {401, 403}:
                    raise DeepSeekAuthError(
                        "DeepSeek 鉴权失败（HTTP 401/403）。请确认 .env 中的 "
                        "NOTICE_PARSER_DEEPSEEK_API_KEY 是有效的当前密钥。"
                    ) from exc
                if exc.status == 400:
                    raise DeepSeekError(
                        "DeepSeek 拒绝了请求（HTTP 400）。请检查模型名、请求参数或输入是否超过上下文上限。"
                        + (f" API 信息：{exc.message}" if exc.message else "")
                    ) from exc
                retryable = exc.status in {408, 409, 425, 429} or 500 <= exc.status <= 599
                if not retryable:
                    raise DeepSeekError(
                        f"DeepSeek 请求失败（HTTP {exc.status}）：{exc.message}"
                    ) from exc
                last_problem = f"HTTP {exc.status}"
                if attempt >= max_attempts - 1:
                    break
                delay = exc.retry_after
                if delay is None:
                    delay = min(30.0, float(2**attempt)) + 0.15 * (attempt + 1)
                self.delay(min(60.0, max(0.0, delay)))
            except _RetryableError as exc:
                last_problem = str(exc)
                if attempt >= max_attempts - 1:
                    break
                self.delay(min(30.0, float(2**attempt)) + 0.15 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as exc:
                last_problem = type(exc).__name__
                if attempt >= max_attempts - 1:
                    break
                self.delay(min(30.0, float(2**attempt)) + 0.15 * (attempt + 1))
            except OSError as exc:
                last_problem = type(exc).__name__
                if attempt >= max_attempts - 1:
                    break
                self.delay(min(30.0, float(2**attempt)) + 0.15 * (attempt + 1))

        raise DeepSeekError(
            f"DeepSeek 请求在重试 {self.settings.max_retries} 次后仍失败"
            + (f"（{last_problem}）" if last_problem else "")
        )
