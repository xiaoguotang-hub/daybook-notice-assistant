from __future__ import annotations

import os
import unittest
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


if __name__ == "__main__":
    unittest.main()

