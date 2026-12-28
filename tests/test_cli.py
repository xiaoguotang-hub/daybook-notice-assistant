from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import notice_parser.cli as cli
from notice_parser.client import Completion


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"


class FakeClient:
    def __init__(self, settings):
        self.settings = settings

    def complete(self, system_prompt, user_prompt):
        payload = json.loads(user_prompt.split("\n", 1)[1])
        messages = payload["messages"]
        target = next(m for m in messages if "奖学金" in m["text"])
        items = [
            {
                "category": "must_do",
                "title": "奖学金申请材料提交",
                "action": "交辅导员签字后的申请表至 A 栋 201",
                "steps": ["找辅导员签字", "交至 A 栋 201"],
                "deadline": {
                    "raw": "9月11日（周五）17:00前",
                    "local": "2026-09-11T17:00:00+08:00",
                    "precision": "datetime",
                },
                "event_start": None,
                "relevance_reason": "通知面向 2022 级本科生，与档案年级一致",
                "confidence": 0.94,
                "evidence": [
                    {
                        "message_id": target["id"],
                        "quote": "请2022级本科生在9月11日（周五）17:00前，将辅导员签字后的《奖学金申请表》交至A栋201。",
                    }
                ],
                "uncertainties": [],
            }
        ]
        return Completion(
            content=json.dumps({"items": items}, ensure_ascii=False),
            prompt_tokens=123,
            completion_tokens=45,
            total_tokens=168,
        )


class TestCli(unittest.TestCase):
    def _run_quiet(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_dry_run_needs_no_key_and_writes_prompts(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            with patch.dict(
                os.environ,
                {
                    "NOTICE_PARSER_DEEPSEEK_API_KEY": "",
                    "DEEPSEEK_API_KEY": "",
                    "NOTICE_PARSER_CACHE": "0",
                },
                clear=False,
            ):
                code, stdout, stderr = self._run_quiet(
                    [
                        "parse",
                        "--input",
                        str(FIXTURES / "wechat_messages.json"),
                        "--profile",
                        str(ROOT / "config" / "profile.example.json"),
                        "--out-dir",
                        str(out),
                        "--dry-run",
                        "--quiet",
                    ]
                )
            self.assertEqual(code, 0, stderr)
            prompts = list((out / "prompts").glob("*.txt"))
            self.assertEqual(len(prompts), 1)  # all sample group messages fit in one batch
            text = prompts[0].read_text(encoding="utf-8")
            self.assertIn("SYSTEM PROMPT", text)
            self.assertIn("奖学金", text)
            self.assertNotIn("wxid_teacher_demo", text)  # raw account identifiers are not sent
            manifest = json.loads((out / "run_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["mode"], "dry_run")
            self.assertEqual(manifest["ingest"]["selected_messages"], 4)
            self.assertEqual(manifest["unresolved"]["count"], 1)
            self.assertNotIn("DEEPSEEK_API_KEY", json.dumps(manifest))
            self.assertIn("dry-run", stdout)

    def test_end_to_end_with_fake_client_writes_tasks_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            cache = Path(tmp) / "cache"
            env = {
                "NOTICE_PARSER_DEEPSEEK_API_KEY": "test-key-not-a-real-secret",
                "DEEPSEEK_API_KEY": "",
                "NOTICE_PARSER_CACHE_DIR": str(cache),
                "DEEPSEEK_MODEL": "deepseek-flash",
                "NOTICE_PARSER_CACHE": "1",
            }
            with patch.dict(os.environ, env, clear=False), patch.object(
                cli, "DeepSeekClient", FakeClient
            ):
                code, stdout, stderr = self._run_quiet(
                    [
                        "parse",
                        "--input",
                        str(FIXTURES / "wechat_messages.json"),
                        "--profile",
                        str(ROOT / "config" / "profile.example.json"),
                        "--out-dir",
                        str(out),
                        "--quiet",
                    ]
                )
            self.assertEqual(code, 0, stderr)
            tasks = json.loads((out / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(tasks["schema_version"], "0.1")
            self.assertEqual(len(tasks["tasks"]), 1)
            task = tasks["tasks"][0]
            self.assertEqual(task["status"], "must_do")
            self.assertEqual(task["deadline"]["at"], "2026-09-11T17:00:00+08:00")
            digest = (out / "digest.md").read_text(encoding="utf-8")
            self.assertIn("必须处理（1）", digest)
            self.assertIn("奖学金申请材料提交", digest)
            self.assertIn("未能读取的媒体消息（1 条）", digest)
            manifest_text = (out / "run_manifest.json").read_text(encoding="utf-8")
            self.assertNotIn("test-key-not-a-real-secret", manifest_text)
            manifest = json.loads(manifest_text)
            self.assertEqual(manifest["ai"]["usage"]["prompt_tokens"], 123)
            self.assertEqual(manifest["tasks"]["must_do"], 1)
            self.assertTrue(any(cache.glob("*.json")))
            self.assertIn("完成：必须处理 1 条", stdout)


if __name__ == "__main__":
    unittest.main()
