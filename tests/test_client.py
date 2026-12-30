from __future__ import annotations

import socket
import urllib.error
import unittest

from notice_parser.client import (
    DeepSeekAuthError,
    DeepSeekClient,
    DeepSeekError,
    DeepSeekTruncatedError,
    _APIHTTPError,
)
from notice_parser.config import ConfigError, Settings


def _settings(**overrides) -> Settings:
    values = {
        "api_key": "not-a-real-key",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "thinking": "disabled",
        "max_tokens": 4096,
        "timeout_s": 30.0,
        "max_retries": 0,
        "temperature": 0.1,
    }
    values.update(overrides)
    return Settings(**values)


def _success(content: str = '{"items": []}') -> dict:
    return {
        "id": "completion-demo",
        "model": "deepseek-flash",
        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
            "prompt_cache_hit_tokens": 30,
        },
    }


class TestDeepSeekClient(unittest.TestCase):
    def test_payload_uses_json_mode_non_thinking_and_returns_usage(self):
        captured = {}
        client = DeepSeekClient(_settings())

        def fake_post(api_key, payload):
            captured["key"] = api_key
            captured["payload"] = payload
            return _success()

        client._post = fake_post  # type: ignore[method-assign]
        completion = client.complete("system prompt", "user prompt")
        self.assertEqual(captured["key"], "not-a-real-key")
        payload = captured["payload"]
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertEqual(completion.prompt_tokens, 100)
        self.assertEqual(completion.completion_tokens, 20)
        self.assertEqual(completion.prompt_cache_hit_tokens, 30)
        self.assertEqual(completion.total_tokens, 120)

    def test_retryable_http_error_is_retried(self):
        calls = []
        sleeps = []

        def fake_post(api_key, payload):
            calls.append(1)
            if len(calls) == 1:
                raise _APIHTTPError(429, "rate limited", 0.01)
            return _success()

        client = DeepSeekClient(_settings(max_retries=1), sleep=sleeps.append)
        client._post = fake_post  # type: ignore[method-assign]
        completion = client.complete("system", "user")
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [0.01])
        self.assertEqual(completion.content, '{"items": []}')

    def test_auth_error_is_not_retried(self):
        calls = []

        def fake_post(api_key, payload):
            calls.append(1)
            raise _APIHTTPError(401, "invalid key")

        client = DeepSeekClient(_settings(max_retries=3), sleep=lambda _: None)
        client._post = fake_post  # type: ignore[method-assign]
        with self.assertRaises(DeepSeekAuthError):
            client.complete("system", "user")
        self.assertEqual(len(calls), 1)

    def test_truncated_output_is_not_silently_accepted(self):
        def fake_post(api_key, payload):
            result = _success('{"items": [')
            result["choices"][0]["finish_reason"] = "length"
            return result

        client = DeepSeekClient(_settings())
        client._post = fake_post  # type: ignore[method-assign]
        with self.assertRaises(DeepSeekTruncatedError):
            client.complete("system", "user")

    def test_http_failures_are_classified_and_redact_the_api_key(self):
        cases = [
            (401, "ai_auth", "鉴权"),
            (403, "ai_auth", "鉴权"),
            (402, "ai_balance", "余额不足"),
            (429, "ai_rate_limit", "频率受限"),
            (400, "ai_request", "请求参数"),
            (404, "ai_not_found", "不存在"),
            (503, "ai_upstream", "服务暂时异常"),
        ]
        for status, code, wording in cases:
            with self.subTest(status=status):
                def fake_post(api_key, payload):
                    raise _APIHTTPError(status, f"provider detail for {api_key}")
                client = DeepSeekClient(_settings(max_retries=0))
                client._post = fake_post  # type: ignore[method-assign]
                with self.assertRaises(DeepSeekError) as caught:
                    client.complete("system", "user")
                error = caught.exception
                self.assertEqual(error.code, code)
                self.assertEqual(error.status, status)
                self.assertIn(wording, str(error))
                self.assertNotIn("not-a-real-key", str(error))

    def test_network_and_timeout_failures_have_distinct_codes(self):
        def offline(api_key, payload):
            raise urllib.error.URLError("offline")

        client = DeepSeekClient(_settings(max_retries=0))
        client._post = offline  # type: ignore[method-assign]
        with self.assertRaises(DeepSeekError) as caught:
            client.complete("system", "user")
        self.assertEqual(caught.exception.code, "ai_network")
        self.assertIn("网络", str(caught.exception))

        def slow(api_key, payload):
            raise socket.timeout("timed out")

        client = DeepSeekClient(_settings(max_retries=0))
        client._post = slow  # type: ignore[method-assign]
        with self.assertRaises(DeepSeekError) as caught:
            client.complete("system", "user")
        self.assertEqual(caught.exception.code, "ai_timeout")
        self.assertIn("超时", str(caught.exception))

    def test_network_error_recovers_on_retry(self):
        calls = []

        def flaky(api_key, payload):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.URLError("offline")
            return _success()

        client = DeepSeekClient(_settings(max_retries=1), sleep=lambda _: None)
        client._post = flaky  # type: ignore[method-assign]
        completion = client.complete("system", "user")
        self.assertEqual(completion.content, '{"items": []}')
        self.assertEqual(len(calls), 2)

    def test_missing_key_is_reported_before_any_request(self):
        client = DeepSeekClient(_settings(api_key=None))
        with self.assertRaises(ConfigError):
            client.complete("system", "user")

    def test_dead_system_proxy_falls_back_to_direct_and_sticks(self):
        from unittest.mock import MagicMock, patch
        from urllib.error import URLError

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"ok": true}'

        opener = MagicMock()
        opener.open.return_value = Response()
        client = DeepSeekClient(_settings())

        def poison_proxy(request, timeout=None):
            # urllib's proxy handler mutates Request; a re-used object would
            # keep pointing at the dead proxy for the direct fallback.
            request.set_proxy("127.0.0.1:7897", "http")
            raise URLError(ConnectionRefusedError(10061, "proxy down"))

        with patch(
            "notice_parser.client.urllib.request.urlopen",
            side_effect=poison_proxy,
        ) as urlopen_mock, patch(
            "notice_parser.client.urllib.request.build_opener", return_value=opener
        ) as build_opener:
            self.assertEqual(client._post("key", {"x": 1}), {"ok": True})
            self.assertEqual(urlopen_mock.call_count, 1)
            self.assertEqual(opener.open.call_count, 1)
            self.assertEqual(build_opener.call_count, 1)
            self.assertEqual(opener.open.call_args[0][0].host, "api.deepseek.com")

            # The direct path is remembered for subsequent batches.
            self.assertEqual(client._post("key", {"x": 2}), {"ok": True})
            self.assertEqual(urlopen_mock.call_count, 1)
            self.assertEqual(opener.open.call_count, 2)
            self.assertEqual(build_opener.call_count, 2)


if __name__ == "__main__":
    unittest.main()
