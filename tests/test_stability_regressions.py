"""Regression tests from the 0.13.0 stability audit (isolated synthetic stores)."""
import unittest
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock
from unittest.mock import patch

from tests import test_planner_m3 as base
from tests.test_planner_api import FIXED_NOW, manual_task, point
from notice_app.planner import adoption
from notice_app import store as store_module
from notice_app.store import Store, _MatchIndex, _match_score


class AdoptionReplayStress(unittest.TestCase):
    setUp = base.AdoptionTest.setUp
    tearDown = base.AdoptionTest.tearDown
    seed = base.AdoptionTest.seed
    prepare = base.AdoptionTest.prepare
    request = base.AdoptionTest.request
    context = base.AdoptionTest.context
    apply = base.AdoptionTest.apply
    snapshot = base.AdoptionTest.snapshot

    def test_concurrent_identical_adoption_replay_is_idempotent(self):
        """A duplicate that starts before the first commit must still get 200."""
        self.prepare(2)
        baseline_events = self.store.conn.execute(
            "SELECT COUNT(*) FROM task_events WHERE kind='user_plan'"
        ).fetchone()[0]
        original = adoption.service.preview_for_store
        entered = Event()
        release = Event()
        gate = Lock()
        calls = [0]

        def racing_preview(*args, **kwargs):
            result = original(*args, **kwargs)
            with gate:
                calls[0] += 1
                first = calls[0] == 1
            if first:
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test gate timed out")
            return result

        with patch.object(adoption.service, "preview_for_store", racing_preview):
            with ThreadPoolExecutor(max_workers=1) as pool:
                first = pool.submit(
                    self.request, "POST", "/api/planner/apply", self.body
                )
                try:
                    self.assertTrue(entered.wait(5), "first request did not reach preview")
                    second_status, second = self.request(
                        "POST", "/api/planner/apply", self.body
                    )
                    self.assertEqual(second_status, 200, second)
                    release.set()
                    first_status, first_body = first.result(timeout=10)
                finally:
                    release.set()
        self.assertEqual(first_status, 200, first_body)
        self.assertEqual(first_body, second)
        self.assertEqual(
            self.store.conn.execute(
                "SELECT COUNT(*) FROM app_meta WHERE key GLOB 'planner_action:*'"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.store.conn.execute(
                "SELECT COUNT(*) FROM task_events WHERE kind='user_plan'"
            ).fetchone()[0],
            baseline_events + 2,
        )
        for tid in ("A", "B"):
            self.assertTrue(self.store.get_task(tid)["plan"]["segments"])


class MatchIndexStress(unittest.TestCase):
    def test_new_task_bulk_does_not_do_quadratic_fuzzy_scoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "bulk.sqlite3")
            try:
                tasks = [
                    manual_task(
                        f"bulk-{i}",
                        f"新批量任务{i}",
                        deadline=point("2026-12-26T22:00:00+08:00"),
                    )
                    for i in range(500)
                ]
                original = store_module._match_score
                calls = [0]

                def counting(left, right):
                    calls[0] += 1
                    return original(left, right)

                with patch.object(store_module, "_match_score", counting):
                    result = store.save_manual_tasks(tasks)
                self.assertEqual(result["created"], 500)
                # Before the index this was ~124,750 calls; candidates are O(N).
                self.assertLess(calls[0], 1500)
            finally:
                store.close()

    def test_candidate_buckets_preserve_bruteforce_best_match(self):
        deadline = point("2026-12-26T22:00:00+08:00")
        other_deadline = point("2026-12-27T09:00:00+08:00")
        conv = {"platform": "wechat", "conversation_id": "group-1"}
        existing = [
            {"id": "same-id", "title": "完全不同", "review_flags": [],
             "evidence": [{"message_id": "m0", **conv}], "deadline": deadline},
            {"id": "same-conv-fuzzy", "title": "完成实验报告", "review_flags": [],
             "evidence": [{"message_id": "m1", **conv}], "deadline": deadline},
            {"id": "same-conv-correction", "title": "交作业", "review_flags": [],
             "evidence": [{"message_id": "m2", **conv}], "deadline": other_deadline},
            {"id": "shared-evidence", "title": "共享证据的任务", "review_flags": [],
             "evidence": [{"message_id": "m-shared"}], "deadline": deadline},
            {"id": "manual-shared", "title": "手填截止", "review_flags": [],
             "evidence": [{"message_id": "m-manual", **conv}],
             "deadline": {**deadline, "manual": True}},
            {"id": "flagged", "title": "特批风险", "review_flags": ["local_risk"],
             "evidence": [{"message_id": "m-flag", **conv}], "deadline": deadline},
            {"id": "same-title-other-group", "title": "同标题", "review_flags": [],
             "evidence": [{"message_id": "m3", "platform": "wechat",
                           "conversation_id": "group-2"}], "deadline": deadline},
        ]
        incoming = [
            {"id": "same-id", "title": "没关系", "review_flags": [], "evidence": [],
             "deadline": None},
            {"id": "new-1", "title": "完成实验报告", "review_flags": [],
             "evidence": [{"message_id": "m-new", **conv}], "deadline": deadline},
            {"id": "new-2", "title": "交作业", "review_flags": [],
             "evidence": [
                 {"message_id": "m-new2", **conv, "verified": True,
                  "quote": "更正，改到明天"},
                 {"message_id": "m2-copy"},
             ], "deadline": other_deadline},
            {"id": "new-3", "title": "共享证据的任务", "review_flags": [],
             "evidence": [{"message_id": "m-shared"}], "deadline": deadline},
            {"id": "new-4", "title": "手填截止", "review_flags": [],
             "evidence": [{"message_id": "m-manual", **conv}], "deadline": deadline},
            {"id": "new-5", "title": "特批风险", "review_flags": [],
             "evidence": [{"message_id": "m-flag", **conv}], "deadline": deadline},
            {"id": "new-6", "title": "同标题", "review_flags": [],
             "evidence": [{"message_id": "m-new6", **conv}], "deadline": deadline},
        ]
        index = _MatchIndex(existing)
        for task in incoming:
            brute = []
            for candidate in existing:
                score = _match_score(task, candidate)
                if score > 0:
                    brute.append((score, candidate["id"]))
            candidates = index.candidates(task)
            ranked = [(score, candidate["id"])
                      for candidate in candidates
                      for score in [_match_score(task, candidate)] if score > 0]
            self.assertEqual(max(brute, default=(0, None)),
                             max(ranked, default=(0, None)), task["id"])
            self.assertTrue(
                {id(c) for c in candidates}
                >= {id(c) for c in existing if _match_score(task, c) > 0}
            )
            # Also compare the first best in original order for tie breaking.
            expected = None
            best = 0
            for candidate in existing:
                score = _match_score(task, candidate)
                if score > best:
                    expected, best = candidate, score
            got = None
            got_score = 0
            for candidate in candidates:
                score = _match_score(task, candidate)
                if score > got_score:
                    got, got_score = candidate, score
            self.assertIs(got, expected, task["id"])


if __name__ == "__main__":
    unittest.main()
