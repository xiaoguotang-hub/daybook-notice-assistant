from __future__ import annotations

import unittest

from notice_parser.models import Evidence, RawItem, TimePoint
from notice_parser.tasks import RawDraft, assemble_tasks, parse_ai_payload

from tests.helpers import make_message


CONTENT = "请2022级本科生在9月11日（周五）17:00前，将辅导员签字后的《奖学金申请表》交至A栋201。"


def _draft(
    message_id: str,
    *,
    allowed_ids: set[str] | None = None,
    **overrides,
) -> RawDraft:
    values = {
        "category": "must_do",
        "title": "奖学金申请材料提交",
        "action": "将辅导员签字后的申请表交至 A 栋 201",
        "steps": ["找辅导员签字", "交至 A 栋 201"],
        "deadline": TimePoint(
            raw="9月11日（周五）17:00前",
            local="2026-09-11T17:00:00+08:00",
            precision="datetime",
        ),
        "event_start": None,
        "relevance_reason": "通知面向 2022 级本科生，与档案中的年级一致",
        "confidence": 0.95,
        "evidence": [Evidence(message_id=message_id, quote=CONTENT)],
        "uncertainties": [],
    }
    values.update(overrides)
    item = RawItem(**values)
    return RawDraft(
        item=item,
        allowed_ids=frozenset(allowed_ids if allowed_ids is not None else {message_id}),
    )


class TestTaskAssembly(unittest.TestCase):
    def test_valid_must_do_is_grounded_and_confirmed(self):
        message = make_message(CONTENT, id="m_valid")
        tasks = assemble_tasks([_draft("m_valid")], {"m_valid": message})
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual(task.status, "must_do")
        self.assertEqual(task.review_flags, [])
        self.assertEqual(task.deadline.at, "2026-09-11T17:00:00+08:00")
        self.assertIs(task.evidence[0].verified, True)
        self.assertEqual(task.evidence[0].conversation_name, "XX学院2022级通知群")

    def test_unverified_quote_routes_to_review(self):
        message = make_message(CONTENT, id="m_bad_quote")
        draft = _draft(
            "m_bad_quote",
            evidence=[
                Evidence(
                    message_id="m_bad_quote",
                    quote="请全体同学在9月11日前交表",  # not in the original text
                )
            ],
        )
        task = assemble_tasks([draft], {"m_bad_quote": message})[0]
        self.assertEqual(task.status, "needs_review")
        self.assertIn("evidence_quote_unverified", task.review_flags)
        self.assertIn("no_verified_evidence", task.review_flags)
        self.assertIn("deadline_not_grounded", task.review_flags)
        self.assertIs(task.evidence[0].verified, False)

    def test_evidence_must_come_from_current_batch(self):
        message = make_message(CONTENT, id="m_allowed")
        draft = _draft("m_allowed", allowed_ids={"m_other"})
        task = assemble_tasks([draft], {"m_allowed": message})[0]
        self.assertEqual(task.status, "needs_review")
        self.assertIn("evidence_message_invalid", task.review_flags)

    def test_deadline_must_be_present_in_cited_message(self):
        content = "请提交奖学金申请表，截止9月11日17:00。"
        message = make_message(content, id="m_ground")
        draft = _draft(
            "m_ground",
            deadline=TimePoint(
                raw="9月11日17:00前",
                local="2026-09-11T17:00:00+08:00",
                precision="datetime",
            ),
            evidence=[Evidence(message_id="m_ground", quote=content)],
        )
        task = assemble_tasks([draft], {"m_ground": message})[0]
        self.assertEqual(task.status, "needs_review")
        self.assertIn("deadline_not_grounded", task.review_flags)

    def test_event_and_missing_deadline_paths(self):
        content = "周五下午3点在一教201开班会，请准时参加。"
        message = make_message(content, id="m_event", ts_local="2026-09-07T18:00:00+08:00")
        event = _draft(
            "m_event",
            category="event",
            title="班会",
            action="准时参加班会",
            steps=[],
            deadline=None,
            event_start=TimePoint(
                raw="周五下午3点", local="2026-09-11T15:00:00+08:00", precision="datetime"
            ),
            evidence=[Evidence(message_id="m_event", quote=content)],
        )
        task = assemble_tasks([event], {"m_event": message})[0]
        self.assertEqual(task.status, "event")
        self.assertEqual(task.event_start.at, "2026-09-11T15:00:00+08:00")

        missing = _draft("m_event", deadline=None, category="must_do")
        bad_task = assemble_tasks([missing], {"m_event": message})[0]
        self.assertEqual(bad_task.status, "needs_review")
        self.assertIn("deadline_missing", bad_task.review_flags)

    def test_maybe_is_always_review_even_with_good_evidence(self):
        message = make_message(CONTENT, id="m_maybe")
        draft = _draft(
            "m_maybe",
            category="maybe",
            relevance_reason="无法确认用户是否属于 2022 级本科生",
        )
        task = assemble_tasks([draft], {"m_maybe": message})[0]
        self.assertEqual(task.status, "needs_review")
        self.assertEqual(task.ai_category, "maybe")
        self.assertEqual(task.review_flags, [])

    def test_duplicate_items_from_two_messages_merge_evidence(self):
        first_content = "请在9月11日17:00前提交材料。"
        second_content = "再次提醒：9月11日17:00前提交材料。"
        messages = {
            "m_one": make_message(first_content, id="m_one"),
            "m_two": make_message(second_content, id="m_two", sender="班长"),
        }
        times = dict(
            deadline=TimePoint(
                raw="9月11日17:00前",
                local="2026-09-11T17:00:00+08:00",
                precision="datetime",
            )
        )
        a = _draft(
            "m_one",
            title="提交材料",
            action="提交材料",
            evidence=[Evidence(message_id="m_one", quote=first_content)],
            **times,
        )
        b = _draft(
            "m_two",
            title="提交材料",
            action="提交材料",
            evidence=[Evidence(message_id="m_two", quote=second_content)],
            **times,
        )
        tasks = assemble_tasks([a, b], messages)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].status, "must_do")
        self.assertEqual(len(tasks[0].evidence), 2)
        self.assertEqual({entry.message_id for entry in tasks[0].evidence}, {"m_one", "m_two"})

    def test_parse_ai_payload_reports_bad_items_without_losing_good_ones(self):
        payload = (
            '{"items": ['
            '{"category": "must_do", "title": "A", "confidence": 0.9},'
            '{"category": "unknown", "title": "B"}'
            "]}"
        )
        items, issues = parse_ai_payload(payload)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "A")
        self.assertEqual(len(issues), 1)
        self.assertIn("category", issues[0])


if __name__ == "__main__":
    unittest.main()

