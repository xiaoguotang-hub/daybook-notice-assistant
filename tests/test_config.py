from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notice_parser.config import Settings


class TestSettings(unittest.TestCase):
    def test_project_specific_key_takes_priority(self):
        env = {
            "NOTICE_PARSER_DEEPSEEK_API_KEY": "project-specific",
            "DEEPSEEK_API_KEY": "generic",
        }
        with patch.dict(os.environ, env, clear=False):
            settings = Settings.from_env()
        self.assertEqual(settings.api_key, "project-specific")

    def test_generic_key_is_a_fallback(self):
        env = {
            "NOTICE_PARSER_DEEPSEEK_API_KEY": "",
            "DEEPSEEK_API_KEY": "generic",
        }
        with patch.dict(os.environ, env, clear=False):
            settings = Settings.from_env()
        self.assertEqual(settings.api_key, "generic")

    def test_settings_strip_wrapping_spaces_and_quotes_from_the_key(self):
        for raw in ("  test-key-123456  ", '"test-key-123456"', "'test-key-123456'"):
            with self.subTest(raw=raw):
                with patch.dict(os.environ, {
                    "NOTICE_PARSER_DEEPSEEK_API_KEY": raw,
                    "DEEPSEEK_API_KEY": "generic-key-123456",
                }, clear=True):
                    self.assertEqual(Settings.from_env().api_key, "test-key-123456")

    def test_env_file_overrides_inherited_stale_value(self):
        from notice_app import cli

        with tempfile.TemporaryDirectory() as td:
            (Path(td) / ".env").write_text(
                "NOTICE_PARSER_DEEPSEEK_API_KEY=new-key-123456\n", encoding="utf-8"
            )
            with patch.dict(os.environ, {
                "NOTICE_PARSER_DEEPSEEK_API_KEY": "old-key-123456",
            }, clear=False), patch.object(cli, "PROJECT_ROOT", Path(td)):
                cli._load_environment()
                self.assertEqual(Settings.from_env().api_key, "new-key-123456")

    def test_frozen_root_and_env_file_with_spaces_and_chinese(self):
        from notice_app import cli, paths

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "Daybook 中文 目录"
            root.mkdir()
            exe = root / "Daybook.exe"
            exe.write_bytes(b"")
            (root / ".env").write_text(
                "NOTICE_PARSER_DEEPSEEK_API_KEY=space-path-key-123456\n", encoding="utf-8"
            )
            with patch.object(paths, "is_frozen", return_value=True), \
                    patch.object(paths.sys, "executable", str(exe)):
                self.assertEqual(paths.project_root(), root.resolve())
            with patch.object(cli, "PROJECT_ROOT", root), \
                    patch.dict(os.environ, {"NOTICE_PARSER_DEEPSEEK_API_KEY": ""}, clear=False):
                cli._load_environment()
                self.assertEqual(Settings.from_env().api_key, "space-path-key-123456")


if __name__ == "__main__":
    unittest.main()
