from __future__ import annotations

import io
import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from notice_parser.client import Completion, DeepSeekAuthError, DeepSeekClient
from notice_parser.providers import ProviderError, list_provider_models, models_url, provider_options
from notice_app.sync import SyncService
from tests import test_server


class ProfileImportAndModelSettingsApi(unittest.TestCase):
    """Local UI-facing settings writes: profile import and model API settings."""

    def setUp(self):
        test_server.TestServer.setUp(self)
        self.profile_path = Path(self._tmp.name) / "config" / "profile.json"
        self.env_path = Path(self._tmp.name) / "config" / ".env"
        self.ctx.profile_path = self.profile_path
        self.ctx.env_path = self.env_path

    def tearDown(self):
        return test_server.TestServer.tearDown(self)

    def request(self, *args, **kwargs):
        return test_server.TestServer.request(self, *args, **kwargs)

    def state(self):
        return test_server.TestServer.state(self)

    def test_profile_import_saves_atomically_updates_state_and_keeps_backup(self):
        first = {"name": "小林", "grade": "2022级", "groups": {"示例班": {"my_role": "班长"}}}
        status, result = self.request("POST", "/api/profile/import", first)
        self.assertEqual(status, 200)
        self.assertEqual(result["profile_name"], "小林")
        saved = json.loads(self.profile_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["name"], "小林")
        self.assertEqual(saved["groups"]["示例班"]["my_role"], "班长")
        self.assertEqual(self.state()["settings"]["profile_name"], "小林")
        self.assertEqual(self.profile_path.parent, self.profile_path.parent)
        self.assertEqual(list(self.profile_path.parent.glob("*.tmp")), [])

        status, _ = self.request("POST", "/api/profile/import", {"name": "小周"})
        self.assertEqual(status, 200)
        backup = self.profile_path.with_name(self.profile_path.name + ".bak")
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8"))["name"], "小林")
        self.assertEqual(self.state()["settings"]["profile_name"], "小周")

    def test_profile_import_rejects_bad_shapes_without_writing(self):
        cases = (
            ({}, "name"),
            ({"name": "  "}, "name"),
            ({"name": "小林", "groups": []}, "groups"),
            ({"name": "小林", "groups": {"示例班": "班长"}}, "groups"),
            ({"name": "小林", "groups": {"": {}}}, "groups"),
        )
        for payload, expected_word in cases:
            status, result = self.request("POST", "/api/profile/import", payload)
            self.assertEqual(status, 400, payload)
            self.assertFalse(result["ok"])
            self.assertIn(expected_word, result["error"])
        self.assertFalse(self.profile_path.exists())

    def test_profile_import_needs_configured_path(self):
        self.ctx.profile_path = None
        status, result = self.request("POST", "/api/profile/import", {"name": "小林"})
        self.assertEqual(status, 409)
        self.assertFalse(result["ok"])

    def test_model_settings_save_env_and_do_not_echo_secret(self):
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        self.env_path.write_text(
            "# local settings\nDEEPSEEK_API_KEY=legacy-key\nOTHER=keep-me\nDEEPSEEK_MODEL=old-model\n",
            encoding="utf-8",
        )
        self.ctx.settings = replace(self.ctx.settings, api_key=None, model="deepseek-flash")
        self.worker.service = type("S", (), {"settings": self.ctx.settings})()
        secret = "sk-test-1234567890abcdef"
        status, result = self.request("POST", "/api/settings/model", {"api_key": secret, "model": "deepseek-chat"})
        self.assertEqual(status, 200)
        self.assertTrue(result["api_key_configured"])
        self.assertEqual(result["model"], "deepseek-chat")
        self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(self.ctx.settings.api_key, secret)
        self.assertEqual(self.ctx.settings.model, "deepseek-chat")
        self.assertEqual(self.worker.service.settings, self.ctx.settings)
        env = self.env_path.read_text(encoding="utf-8")
        self.assertIn("# local settings", env)
        self.assertIn("OTHER=keep-me", env)
        self.assertIn("DEEPSEEK_API_KEY=legacy-key", env)
        self.assertIn("DEEPSEEK_MODEL=deepseek-chat", env)
        self.assertIn("NOTICE_PARSER_DEEPSEEK_API_KEY=" + secret, env)
        self.assertEqual(len([line for line in env.splitlines() if line.startswith("DEEPSEEK_MODEL=")]), 1)
        self.assertEqual(self.state()["settings"]["api_key_configured"], True)
        self.assertEqual(self.ctx.settings.provider, "deepseek")
        self.assertEqual(self.ctx.settings.base_url, "https://api.deepseek.com")

        status, result = self.request("POST", "/api/settings/model", {"model": "deepseek-reasoner"})
        self.assertEqual(status, 200)
        self.assertEqual(self.ctx.settings.api_key, secret)
        self.assertEqual(self.ctx.settings.model, "deepseek-reasoner")
        self.assertIn("NOTICE_PARSER_DEEPSEEK_API_KEY=" + secret, self.env_path.read_text(encoding="utf-8"))
        self.assertNotIn(secret, json.dumps(result))

    def test_model_settings_validation_and_missing_env_path(self):
        for payload in ({}, {"api_key": "short"}, {"api_key": "sk-1234567890abcdef", "model": ""},
                        {"api_key": "sk-1234567890abcdef", "model": "bad model"}):
            status, result = self.request("POST", "/api/settings/model", payload)
            self.assertEqual(status, 400, payload)
            self.assertFalse(result["ok"])
        self.ctx.env_path = None
        status, result = self.request("POST", "/api/settings/model", {"model": "deepseek-chat"})
        self.assertEqual(status, 409)
        self.assertFalse(result["ok"])

    def test_provider_model_list_uses_preset_and_never_saves(self):
        with patch("notice_app.server.list_provider_models", return_value=["gpt-4o-mini", "gpt-4o"]) as listing:
            status, result = self.request("POST", "/api/settings/provider/models", {
                "provider": "openai",
                "base_url": "https://do-not-use.invalid/v1",
                "api_key": "sk-test-1234567890abcdef",
            })
        self.assertEqual(status, 200)
        self.assertEqual(result["models"], ["gpt-4o-mini", "gpt-4o"])
        listing.assert_called_once_with("https://api.openai.com/v1", "sk-test-1234567890abcdef")
        self.assertFalse(self.env_path.exists())
        self.assertEqual(self.ctx.settings.provider, "deepseek")
        self.assertNotIn("sk-test", json.dumps(result))

    def test_provider_model_list_supports_custom_base_url_and_rejects_bad_input(self):
        with patch("notice_app.server.list_provider_models", return_value=["local-model"]) as listing:
            status, result = self.request("POST", "/api/settings/provider/models", {
                "provider": "custom", "base_url": "http://127.0.0.1:11434/v1/",
                "api_key": "sk-test-1234567890abcdef",
            })
        self.assertEqual(status, 200)
        listing.assert_called_once_with("http://127.0.0.1:11434/v1", "sk-test-1234567890abcdef")
        for payload in (
            {"provider": "does-not-exist", "api_key": "sk-test-1234567890abcdef"},
            {"provider": "custom", "base_url": "file:///C:/secret", "api_key": "sk-test-1234567890abcdef"},
        ):
            status, result = self.request("POST", "/api/settings/provider/models", payload)
            self.assertEqual(status, 400)
            self.assertFalse(result["ok"])
        self.ctx.settings = replace(self.ctx.settings, api_key=None)
        status, result = self.request("POST", "/api/settings/provider/models", {"provider": "openai"})
        self.assertEqual(status, 400)
        self.assertIn("API Key", result["error"])

    def test_model_settings_switch_provider_and_custom_base_url(self):
        status, result = self.request("POST", "/api/settings/model", {
            "provider": "qwen", "model": "qwen-plus", "api_key": "sk-test-1234567890abcdef",
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["provider"], "qwen")
        self.assertEqual(result["base_url"], "https://dashscope.aliyuncs.com/compatible-mode/v1")
        self.assertEqual(self.ctx.settings.provider, "qwen")
        env = self.env_path.read_text(encoding="utf-8")
        self.assertIn("NOTICE_PARSER_PROVIDER=qwen", env)
        self.assertIn("DEEPSEEK_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1", env)
        self.assertEqual(self.state()["settings"]["provider"], "qwen")

        status, result = self.request("POST", "/api/settings/model", {
            "provider": "custom", "base_url": "http://127.0.0.1:11434/v1/", "model": "local-model",
        })
        self.assertEqual(status, 400)
        self.assertEqual(self.ctx.settings.provider, "qwen")
        status, result = self.request("POST", "/api/settings/model", {
            "provider": "custom", "base_url": "http://127.0.0.1:11434/v1/", "model": "local-model",
            "api_key": "local-mock-key-123456",
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["provider"], "custom")
        self.assertEqual(self.ctx.settings.base_url, "http://127.0.0.1:11434/v1")
        self.assertEqual(self.ctx.settings.api_key, "local-mock-key-123456")

        status, result = self.request("POST", "/api/settings/model", {
            "provider": "custom", "base_url": "ftp://bad", "model": "local-model",
        })
        self.assertEqual(status, 400)


    def test_provider_profiles_add_activate_edit_delete_and_keep_secret_out(self):
        initial = self.state()["settings"]["provider_profiles"]
        self.assertEqual(len(initial), 1)
        self.assertEqual(initial[0]["id"], "default")
        self.assertTrue(initial[0]["active"])
        secret = "sk-test-1234567890abcdef"
        status, result = self.request("POST", "/api/settings/providers/save", {
            "preset": "openai", "name": "OpenAI 备用", "model": "gpt-4o-mini", "api_key": secret,
        })
        self.assertEqual(status, 200, result)
        self.assertTrue(result["created"])
        pid = result["profile"]["id"]
        self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(self.ctx.settings.provider, "deepseek")  # new inactive profile doesn't switch
        self.assertEqual(len(self.state()["settings"]["provider_profiles"]), 2)
        status, result = self.request("POST", "/api/settings/providers/activate", {"id": pid})
        self.assertEqual(status, 200, result)
        self.assertEqual(self.ctx.settings.provider, "openai")
        self.assertEqual(self.ctx.settings.model, "gpt-4o-mini")
        self.assertEqual(self.ctx.settings.api_key, secret)
        self.assertIn("NOTICE_PARSER_PROVIDER=openai", self.env_path.read_text(encoding="utf-8"))
        status, result = self.request("POST", "/api/settings/providers/save", {
            "id": pid, "name": "OpenAI 主力", "model": "gpt-4o",
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(self.ctx.settings.model, "gpt-4o")  # editing active applies immediately
        self.assertEqual(self.ctx.settings.api_key, secret)  # blank key keeps saved secret
        self.assertNotIn(secret, json.dumps(result))
        status, result = self.request("POST", "/api/settings/providers/delete", {"id": pid})
        self.assertEqual(status, 400)
        status, result = self.request("POST", "/api/settings/providers/activate", {"id": "default"})
        self.assertEqual(status, 200, result)
        self.assertEqual(self.ctx.settings.provider, "deepseek")
        status, result = self.request("POST", "/api/settings/providers/delete", {"id": pid})
        self.assertEqual(status, 200, result)
        self.assertEqual(len(self.state()["settings"]["provider_profiles"]), 1)

    def test_fresh_install_without_legacy_api_key_has_no_default_provider(self):
        self.ctx.settings = replace(self.ctx.settings, api_key=None)
        settings = self.state()["settings"]
        self.assertEqual(settings["provider_profiles"], [])
        self.assertEqual(settings["active_provider_profile"], "")
        # The empty registry must persist as an intentional state instead of
        # re-seeding a default provider on the next state read.
        self.assertEqual(self.state()["settings"]["provider_profiles"], [])
        status, result = self.request("POST", "/api/settings/providers/save", {
            "preset": "openai", "name": "OpenAI 备用", "model": "gpt-4o-mini",
            "api_key": "sk-test-1234567890abcdef",
        })
        self.assertEqual(status, 200, result)
        self.assertTrue(result["created"])
        self.assertEqual(len(self.state()["settings"]["provider_profiles"]), 1)
        self.assertTrue(self.state()["settings"]["provider_profiles"][0]["api_key_configured"])

    def test_saved_key_stays_local_and_bound_to_endpoint(self):
        secret = "mock-local-key-123456"
        status, result = self.request("POST", "/api/settings/providers/save", {
            "preset": "openai", "model": "gpt-4o-mini", "api_key": secret})
        self.assertEqual(status, 200)
        pid = result["profile"]["id"]
        status, result = self.request("POST", "/api/settings/providers/key", {"id": pid})
        self.assertNotEqual(status, 200)
        self.assertNotIn(secret, str(result))
        with patch("notice_app.server.DeepSeekClient.complete") as complete, patch("notice_app.server.list_provider_models") as models:
            for action in ["providers/test", "provider/models", "providers/save"]:
                status, result = self.request("POST", "/api/settings/" + action, {
                    "provider": "custom", "preset": "custom", "base_url": "https://example.org/v1",
                    "profile_id": pid, "id": pid, "model": "mock-model"})
                self.assertEqual(status, 400, action)
                self.assertNotIn(secret, str(result))
            complete.assert_not_called()
            models.assert_not_called()

    def test_provider_activate_refreshes_live_worker_extractor(self):
        old = replace(self.ctx.settings, api_key="old-key-123456")
        extractor = DeepSeekClient(old)
        service = SyncService(self.store, profile_path=self.profile_path,
                              settings=old, extractor=extractor)
        self.worker.service = service
        secret = "sk-test-1234567890abcdef"
        status, result = self.request("POST", "/api/settings/providers/save", {
            "preset": "openai", "name": "OpenAI 备用", "model": "gpt-4o-mini",
            "api_key": secret,
        })
        self.assertEqual(status, 200, result)
        pid = result["profile"]["id"]
        status, result = self.request("POST", "/api/settings/providers/activate", {"id": pid})
        self.assertEqual(status, 200, result)
        self.assertEqual(service.settings.api_key, secret)
        self.assertEqual(service.settings.provider, "openai")
        self.assertEqual(service.settings.model, "gpt-4o-mini")
        self.assertEqual(service.settings.base_url, "https://api.openai.com/v1")
        self.assertEqual(extractor.settings.api_key, secret)
        self.assertEqual(extractor.settings.provider, "openai")
        self.assertEqual(extractor.settings.model, "gpt-4o-mini")
        self.assertEqual(extractor.settings.base_url, "https://api.openai.com/v1")

    def test_legacy_model_settings_refreshes_live_extractor(self):
        old = replace(self.ctx.settings, api_key="old-key-123456")
        extractor = DeepSeekClient(old)
        service = SyncService(self.store, profile_path=self.profile_path,
                              settings=old, extractor=extractor)
        self.worker.service = service
        secret = "sk-test-1234567890abcdef"
        status, result = self.request("POST", "/api/settings/model", {
            "api_key": secret, "model": "deepseek-chat",
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(extractor.settings.api_key, secret)
        self.assertEqual(extractor.settings.model, "deepseek-chat")

    def test_connection_test_uses_form_without_saving_and_reports_new_key_source(self):
        secret = "sk-test-1234567890abcdef"
        before = self.ctx.settings
        with patch("notice_app.server.DeepSeekClient.complete", autospec=True,
                   return_value=Completion(content="OK", model="deepseek-flash")) as complete:
            status, result = self.request("POST", "/api/settings/providers/test", {
                "provider": "deepseek", "model": "deepseek-flash", "api_key": secret,
            })
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["key_source"], "new")
        self.assertEqual(result["model"], "deepseek-flash")
        self.assertGreaterEqual(result["elapsed_ms"], 0)
        self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(self.ctx.settings, before)
        self.assertFalse(self.env_path.exists())
        client = complete.call_args.args[0]
        self.assertEqual(client.settings.api_key, secret)
        self.assertEqual(client.settings.provider, "deepseek")
        self.assertEqual(client.settings.max_retries, 0)

    def test_connection_probe_explicitly_requests_json_in_sent_messages(self):
        # Exercise the actual request body. JSON mode providers can reject
        # prompts that don't mention JSON, even with a valid API key.
        reply = {"choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]}
        with patch("notice_parser.client.urllib.request.urlopen",
                   return_value=io.BytesIO(json.dumps(reply).encode())) as send:
            status, result = self.request("POST", "/api/settings/providers/test", {
                "provider": "deepseek", "model": "deepseek-flash", "api_key": "mock-test-key",
            })
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"], result)
        send.assert_called_once()
        payload = json.loads(send.call_args.args[0].data)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        prompt = " ".join(message["content"] for message in payload["messages"])
        self.assertIn("json", prompt.lower())
        self.assertIn('{"ok":true}', prompt)

    def test_connection_test_distinguishes_saved_and_new_key(self):
        secret = "sk-test-1234567890abcdef"
        status, result = self.request("POST", "/api/settings/providers/save", {
            "preset": "openai", "name": "OpenAI 备用", "model": "gpt-4o-mini", "api_key": secret,
        })
        self.assertEqual(status, 200, result)
        pid = result["profile"]["id"]
        with patch("notice_app.server.DeepSeekClient.complete", autospec=True,
                   return_value=Completion(content="OK", model="gpt-4o-mini")) as complete:
            status, result = self.request("POST", "/api/settings/providers/test", {
                "provider": "openai", "model": "gpt-4o-mini", "profile_id": pid,
            })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["key_source"], "saved")
        self.assertEqual(complete.call_args.args[0].settings.api_key, secret)
        with patch("notice_app.server.DeepSeekClient.complete", autospec=True,
                   return_value=Completion(content="OK", model="gpt-4o-mini")):
            status, result = self.request("POST", "/api/settings/providers/test", {
                "provider": "openai", "model": "gpt-4o-mini", "profile_id": pid, "api_key": secret,
            })
        self.assertEqual(result["key_source"], "saved")
        with patch("notice_app.server.DeepSeekClient.complete", autospec=True,
                   return_value=Completion(content="OK", model="gpt-4o-mini")) as complete:
            status, result = self.request("POST", "/api/settings/providers/test", {
                "provider": "openai", "model": "gpt-4o-mini", "profile_id": pid,
                "api_key": "sk-test-different-key-123456",
            })
        self.assertEqual(result["key_source"], "new")
        self.assertEqual(complete.call_args.args[0].settings.api_key, "sk-test-different-key-123456")

    def test_connection_test_reports_failure_without_leaking_key(self):
        secret = "sk-test-1234567890abcdef"
        failure = DeepSeekAuthError("OpenAI 鉴权失败（HTTP 401）：请检查 API Key")
        with patch("notice_app.server.DeepSeekClient.complete", side_effect=failure):
            status, result = self.request("POST", "/api/settings/providers/test", {
                "provider": "openai", "model": "gpt-4o-mini", "api_key": secret,
            })
        self.assertEqual(status, 200)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "ai_auth")
        self.assertEqual(result["model"], "gpt-4o-mini")
        self.assertGreaterEqual(result["elapsed_ms"], 0)
        self.assertNotIn(secret, json.dumps(result))
        status, result = self.request("POST", "/api/settings/providers/test", {
            "provider": "openai", "model": "gpt-4o-mini",
        })
        self.assertEqual(status, 400)
        self.assertFalse(result["ok"])

    def test_provider_models_uses_saved_profile_key_without_echo(self):
        status, result = self.request("POST", "/api/settings/providers/save", {
            "preset": "openai", "name": "OpenAI 备用", "model": "gpt-4o-mini",
            "api_key": "sk-test-1234567890abcdef",
        })
        pid = result["profile"]["id"]
        with patch("notice_app.server.list_provider_models", return_value=["gpt-4o"]) as listing:
            status, result = self.request("POST", "/api/settings/provider/models", {
                "provider": "openai", "profile_id": pid,
            })
        self.assertEqual(status, 200, result)
        listing.assert_called_once_with("https://api.openai.com/v1", "sk-test-1234567890abcdef")
        self.assertNotIn("sk-test", json.dumps(result))

    def test_provider_balance_endpoint_supported_unsupported_and_error(self):
        initial = self.state()["settings"]["provider_profiles"]
        pid = initial[0]["id"]
        with patch("notice_app.server.fetch_provider_balance", return_value={
            "supported": True, "amount": "39.09", "currency": "CNY", "display": "¥39.09",
        }):
            status, result = self.request("POST", "/api/settings/providers/balance", {"id": pid})
        self.assertEqual(status, 200)
        self.assertEqual(result["display"], "¥39.09")
        with patch("notice_app.server.fetch_provider_balance", return_value={
            "supported": False, "message": "该供应商暂不支持余额查询",
        }):
            status, result = self.request("POST", "/api/settings/providers/balance", {"id": pid})
        self.assertEqual(status, 200)
        self.assertFalse(result["supported"])
        from notice_parser.providers import ProviderError
        with patch("notice_app.server.fetch_provider_balance", side_effect=ProviderError("查询失败")):
            status, result = self.request("POST", "/api/settings/providers/balance", {"id": pid})
        self.assertEqual(status, 200)
        self.assertFalse(result["ok"])
        self.assertIn("查询失败", result["message"])

    def test_profile_fields_form_update_keeps_groups_and_updates_state(self):
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        self.profile_path.write_text(json.dumps({
            "name": "小林", "groups": {"示例群": {"my_role": "班长"}}, "extra": "keep",
        }, ensure_ascii=False), encoding="utf-8")
        status, result = self.request("POST", "/api/profile/fields", {
            "name": "小周", "grade": "2024级", "college": "示例学院", "class_name": "示例2401班",
            "roles": ["团支书"], "courses": "高数\n线代", "aliases": "周周,小周", "notes": "备注",
        })
        self.assertEqual(status, 200, result)
        saved = json.loads(self.profile_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["name"], "小周")
        self.assertEqual(saved["roles"], ["团支书"])
        self.assertEqual(saved["courses"], ["高数", "线代"])
        self.assertEqual(saved["aliases"], ["周周", "小周"])
        self.assertEqual(saved["groups"], {"示例群": {"my_role": "班长"}})
        self.assertEqual(saved["extra"], "keep")
        state = self.state()["settings"]
        self.assertEqual(state["profile_name"], "小周")
        self.assertEqual(state["profile_fields"]["grade"], "2024级")
        self.assertEqual(state["profile_fields"]["courses"], ["高数", "线代"])
        status, result = self.request("POST", "/api/profile/fields", {"name": "  "})
        self.assertEqual(status, 400)


class TestProviderHelpers(unittest.TestCase):
    def test_models_url_and_catalog(self):
        self.assertEqual(models_url("https://api.example.com/v1/"), "https://api.example.com/v1/models")
        self.assertEqual(models_url("https://api.example.com/v1/chat/completions"), "https://api.example.com/v1/models")
        ids = [item["id"] for item in provider_options()]
        self.assertIn("deepseek", ids)
        self.assertIn("custom", ids)
        self.assertNotIn("api_key", provider_options()[0])
        self.assertTrue(provider_options()[0]["api_key_url"].startswith("https://"))
        self.assertEqual(next(p for p in provider_options() if p["id"] == "custom")["api_key_url"], "")

    def test_model_list_parsing_sorted_and_deduplicated(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return b'{"data":[{"id":"z-model"},{"id":"a-model"},{"id":"z-model"}]}'
        with patch("notice_parser.providers.urllib.request.urlopen", return_value=Response()):
            self.assertEqual(list_provider_models("https://api.example.com/v1", "sk-test-1234567890abcdef"),
                             ["a-model", "z-model"])
        with self.assertRaises(ProviderError):
            list_provider_models("file:///C:/secret", "key")


if __name__ == "__main__":
    unittest.main()
