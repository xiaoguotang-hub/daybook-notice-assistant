from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from notice_parser.cache import ResponseCache
from notice_parser.pipeline import run_extraction

from tests.helpers import FakeDeepSeek, make_message


def _builder(payload, call_number):
    messages = payload["messages"]
    target = next(m for m in messages if "提交申请表" in m["text"])
    return [
        {
            "category": "must_do",
            "title": "提交申请表",
            "action": "提交申请表",
            "steps": [],
            "deadline": {
                "raw": "9月11日17:00前",
                "local": "2026-09-11T17:00:00+08:00",
                "precision": "datetime",
            },
            "event_start": None,
            "relevance_reason": "通知面向 2022 级本科生",
            "confidence": 0.93,
            "evidence": [{"message_id": target["id"], "quote": "9月11日17:00前提交申请表"}],
            "uncertainties": [],
        }
    ]


class TestPipeline(unittest.TestCase):
    def test_batches_overlap_dedupes_and_aggregates_usage(self):
        messages = [
            make_message("大家好", id="m_chat_1", ts_local="2026-09-07T10:00:00+08:00"),
            make_message(
                "请于9月11日17:00前提交申请表。",
                id="m_task",
                ts_local="2026-09-07T10:32:00+08:00",
            ),
            make_message("收到", id="m_chat_2", ts_local="2026-09-07T10:33:00+08:00"),
        ]
        profile = {"name": "小林", "grade": "2022级本科生", "roles": []}
        fake = FakeDeepSeek(_builder)
        run = run_extraction(
            messages,
            profile,
            fake,
            model="deepseek-flash",
            max_messages=2,
            max_chars=24_000,
            overlap_messages=1,
        )
        self.assertEqual(run.batch_count, 2)
        self.assertEqual(run.batches_succeeded, 2)
        self.assertEqual(fake.calls, 2)
        self.assertEqual(len(run.tasks), 1)
        task = run.tasks[0]
        self.assertEqual(task.status, "must_do")
        self.assertEqual(task.title, "提交申请表")
        self.assertIs(task.evidence[0].verified, True)
        self.assertEqual(run.usage["prompt_tokens"], 200)
        self.assertEqual(run.usage["completion_tokens"], 40)
        self.assertEqual(run.usage["total_tokens"], 240)
        self.assertEqual(run.errors, [])

    def test_cache_avoids_second_model_call_and_returns_same_task(self):
        messages = [make_message("请于9月11日17:00前提交申请表。", id="m_task_cache")]
        profile = {"name": "小林", "grade": "2022级本科生"}
        with tempfile.TemporaryDirectory() as tmp:
            cache = ResponseCache(Path(tmp) / "cache")
            fake = FakeDeepSeek(_builder)
            first = run_extraction(messages, profile, fake, model="deepseek-flash", cache=cache)
            second = run_extraction(
                [make_message("请于9月11日17:00前提交申请表。", id="m_task_cache")],
                profile,
                fake,
                model="deepseek-flash",
                cache=cache,
            )
            self.assertEqual(fake.calls, 1)
            self.assertEqual(first.batches_cached, 0)
            self.assertEqual(second.batches_cached, 1)
            self.assertEqual(second.usage["prompt_tokens"], 0)
            self.assertEqual(
                [task.model_dump() for task in first.tasks],
                [task.model_dump() for task in second.tasks],
            )

    def test_records_batch_failure_without_dropping_other_batches(self):
        messages = [
            make_message(
                "请于9月11日17:00前提交申请表。",
                id="m_fail",
                conversation_id="aaa@chatroom",
                conversation_name="群A",
            ),
            make_message(
                "请于9月11日17:00前提交申请表。",
                id="m_ok",
                conversation_id="bbb@chatroom",
                conversation_name="群B",
            ),
        ]
        profile = {"name": "小林", "grade": "2022级本科生"}

        class Flaky:
            def __init__(self):
                self.calls = 0

            def complete(self, system_prompt, user_prompt):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("simulated API outage")
                return FakeDeepSeek(_builder).complete(system_prompt, user_prompt)

        run = run_extraction(messages, profile, Flaky(), model="deepseek-flash")
        self.assertEqual(run.batch_count, 2)
        self.assertEqual(run.batches_succeeded, 1)
        self.assertEqual(len(run.errors), 1)
        self.assertEqual(run.errors[0]["kind"], "model_call")
        self.assertEqual(len(run.tasks), 1)
        self.assertEqual(run.tasks[0].status, "must_do")


if __name__ == "__main__":
    unittest.main()

