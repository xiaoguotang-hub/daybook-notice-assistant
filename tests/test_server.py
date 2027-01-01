from __future__ import annotations

import json
import http.client
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from datetime import datetime, timedelta, timezone

from notice_app.runtime import RuntimeState
from notice_app.server import AppContext, make_server
from notice_app.store import SHANGHAI, Store, now_iso
from notice_parser.config import Settings
from tests.helpers import make_message


BASE_EVIDENCE = {
    "message_id": "m_1",
    "quote": "请在12月26日17:00前提交申请表。",
    "verified": True,
    "platform": "wechat",
    "conversation_id": "room1",
    "conversation_name": "示例通知群",
    "sender_name": "王老师",
    "timestamp": "2026-12-24T10:00:00+08:00",
    "is_self": False,
}


def _task(task_id: str, *, status: str = "must_do", category: str = "must_do", **overrides) -> dict:
    task = {
        "id": task_id,
        "status": status,
        "ai_category": category,
        "title": "提交申请表",
        "action": "提交申请表",
        "steps": [],
        "deadline": {"raw": "12月26日17:00前", "at": "2026-12-26T17:00:00+08:00", "precision": "datetime"},
        "event_start": None,
        "relevance_reason": "通知面向 2025 级本科生",
        "confidence": 0.92,
        "review_flags": [],
        "uncertainties": [],
        "evidence": [dict(BASE_EVIDENCE)],
    }
    task.update(overrides)
    return task


class FakeWorker:
    def __init__(self):
        self.triggers = 0
        self.stop_calls = 0

    def trigger(self):
        self.triggers += 1

    def stop_visual(self):
        self.stop_calls += 1


class TestServer(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "state.sqlite3")
        self.source_id = self.store.add_source(
            source="wechat",
            account_id="acct",
            conversation_id="room1",
            conversation_name="示例通知群",
        )
        self.store.ingest_messages(
            self.source_id,
            [make_message("请在12月26日17:00前提交申请表。", id="m_1")],
        )
        self.store.commit_success(
            source_id=self.source_id,
            until=100.0,
            analyzed_message_ids=["m_1"],
            tasks=[_task("t_done")],
            usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            batch_count=1,
            batches_succeeded=1,
            at=now_iso(),
        )
        self.store.commit_success(
            source_id=self.source_id,
            until=200.0,
            analyzed_message_ids=[],
            tasks=[
                _task(
                    "t_review",
                    status="needs_review",
                    category="maybe",
                    title="也许要参加的班会",
                    review_flags=["evidence_missing"],
                    evidence=[],
                )
            ],
            at=now_iso(),
        )
        self.worker = FakeWorker()
        self.runtime = RuntimeState(
            worker_running=True,
            phase="sleeping",
            syncing=False,
            exporter={"available": True, "mode": "python-source"},
            last_cycle_finished_at=now_iso(),
            last_error=None,
        )
        self.ctx = AppContext(
            store=self.store,
            runtime=self.runtime,
            settings=Settings(api_key="test", cache_enabled=False),
            profile_path=None,
            worker=self.worker,
            autostart_info={"installed": True, "task_name": "NoticeAssistant", "detail": "任务状态：已就绪。"},
        )
        self.server = make_server(self.ctx, port=0)
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.store.close()
        self._tmp.cleanup()

    def request(self, method: str, path: str, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with self.opener.open(request, timeout=5) as response:
                raw = response.read()
                if response.headers.get("Content-Type", "").startswith("application/json"):
                    return response.status, json.loads(raw.decode("utf-8"))
                return response.status, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            exc.close()
            try:
                return exc.code, json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return exc.code, raw

    def state(self):
        status, payload = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        return payload

    def test_current_scope_requires_one_enabled_visual_group(self):
        from notice_app.visual import group_row
        from unittest.mock import Mock
        account, room, label = group_row("测试群")
        sid = self.store.add_source(source="wechat", account_id=account,
                                    conversation_id=room, conversation_name=label)
        self.ctx.worker = Mock()
        for candidate in (None, True, self.source_id, sid + 100, str(sid)):
            status, _ = self.request("POST", "/api/sync", {"scope":"current", "source_id":candidate})
            self.assertIn(status, (400, 409))
        self.store.set_meta(f"capture:{sid}", "test")
        self.assertEqual(self.request("POST", "/api/sync", {"scope":"current", "source_id":sid})[0], 409)
        self.store.set_meta(f"capture:{sid}", "")
        self.ctx.worker.trigger.assert_not_called()
        status, _ = self.request("POST", "/api/sync", {"scope":"current", "source_id":sid})
        self.assertEqual(status, 202)
        self.ctx.worker.trigger.assert_called_once_with(f"current:{sid}")

    def test_reset_group_preserves_tasks_and_archives_anchor(self):
        from notice_app.visual import group_row
        account,room,label=group_row("测试群")
        sid=self.store.add_source(source="wechat",account_id=account,conversation_id=room,conversation_name=label)
        key=f"visual_anchor:{sid}"
        self.store.set_meta(key,'["old"]')
        count=len(self.store.list_tasks())
        self.assertEqual(self.request("POST","/api/wechat/group/reset",dict(id=sid))[0],200)
        self.assertIsNone(self.store.get_meta(key))
        self.assertEqual(len(self.store.list_tasks()),count)
        self.assertEqual(self.worker.triggers,0)
        self.assertEqual(self.state()["wechat"]["coverage"][0]["status"],"unread")

    def test_edit_conflict_and_merge(self):
        old=self.store.get_task("t_done")
        base={k:old[k] for k in ("title","action","steps","deadline","event_start","recurrence","user_status")}
        url="/api/tasks/t_done/edit"
        self.assertEqual(self.request("POST",url,{"base":base,"action":"先打印"})[0],200)
        status,payload=self.request("POST",url,{"base":base,"title":"新标题","action":base["action"]})
        self.assertEqual(status,200)
        self.assertEqual(payload["task"]["action"],"先打印")
        self.assertEqual(self.request("POST",url,{"base":base,"title":"过期修改"})[0],400)
        self.assertEqual(self.store.get_task("t_done")["title"],"新标题")

    def test_box_and_feedback(self):
        from notice_app.journal import push
        push(self.store,"test","test",True,[["t_done","2021-01-01T08:00:00+08:00"]])
        msg=self.state()["reminders"]["inbox"][0]
        self.assertEqual(msg["status"],"已过期未查看")
        self.assertEqual(self.request("POST","/api/inbox",dict(id=msg["id"]))[0],200)
        self.assertTrue(self.state()["reminders"]["inbox"][0]["seen"])
        self.assertEqual(self.request("POST","/api/feedback",dict(id="t_done",tag="时间错误"))[0],200)
        code,data=self.request("POST","/api/journal/search",dict(q="申请表"))
        self.assertEqual(code,200)
        self.assertTrue(data["records"])
        self.assertEqual(len(data["cases"]),1)
        self.assertEqual(self.request("POST","/api/feedback",dict(remove=data["cases"][0]["id"]))[0],200)

    def test_atomic_bulk_api(self):
        url = "/api/tasks/bulk"
        ids = ["t_done","t_review"]
        self.assertEqual(self.request("POST",url,dict(ids=ids+["missing"],action="done"))[0],400)
        self.assertEqual(self.store.get_task(ids[0])["user_status"],"open")
        status, result = self.request("POST",url,dict(ids=ids,action="done"))
        self.assertEqual(status,200)
        self.assertEqual(self.request("POST",url,dict(ids=ids,action="undo",undo=result["undo"]))[0],200)
        self.assertTrue(all(self.store.get_task(i)["user_status"]=="open" for i in ids))

    def test_done_selection_is_atomic_and_undo_validates_every_row(self):
        url = "/api/tasks/bulk"
        ids = ["t_done", "t_review"]
        self.store.complete_task("t_done")
        for action in ("restore_done", "clear_done"):
            for bad in (ids, ids[:1] + ["missing"], ["t_done"] * 2, [], [123]):
                with self.subTest(action=action, ids=bad):
                    code, _ = self.request("POST", url, {"ids": bad, "action": action})
                    self.assertEqual(code, 400)
                    first = self.store.get_task("t_done")
                    self.assertEqual(first["user_status"], "done")
                    self.assertIsNone(first["cleared_at"])
        self.store.complete_task("t_review")
        before = [self.store.get_task(tid)["completed_at"] for tid in ids]
        code, result = self.request("POST", url, dict(ids=ids, action="restore_done"))
        self.assertEqual(code, 200)
        self.assertTrue(all(self.store.get_task(tid)["user_status"] == "open" for tid in ids))
        token = result["undo"]
        self.assertTrue(token)
        self.assertEqual(self.request("POST", url, dict(ids=ids, action="undo", undo=token))[0], 200)
        self.assertEqual([self.store.get_task(tid)["completed_at"] for tid in ids], before)
        self.assertEqual(self.request("POST", url, dict(ids=ids, action="undo", undo=token))[0], 400)
        _, result = self.request("POST", url, dict(ids=ids, action="restore_done"))
        self.store.complete_task("t_review")
        code, _ = self.request("POST", url, dict(ids=ids, action="undo", undo=result["undo"]))
        self.assertEqual(code, 400)
        self.assertEqual(self.store.get_task("t_done")["user_status"], "open")

    def test_clear_done_hides_reminders_blocks_stale_actions_and_keeps_dedupe(self):
        from notice_app import journal
        url = "/api/tasks/bulk"
        ids = ["t_done", "t_review"]
        journal.push(self.store, "个人提醒", "不再显示", True, [["t_done", None]])
        self.store.bulk(ids, "done")
        code, result = self.request("POST", url, dict(ids=ids, action="clear_done"))
        self.assertEqual(code, 200)
        self.assertTrue(result["undo"])
        state = self.state()
        self.assertFalse(state["tasks"])
        self.assertNotIn("不再显示", str(state["reminders"]))
        self.assertEqual(self.request("GET", "/api/tasks/t_done/history")[0], 404)
        self.assertEqual(self.request("POST", "/api/tasks/t_done/status", {"status": "open"})[0], 404)
        for action in ("clear_done", "restore_done"):
            self.assertEqual(self.request("POST", url, dict(ids=ids, action=action))[0], 400)
        self.assertEqual(self.request("POST", url, dict(ids=ids, action="undo", undo="bad"))[0], 400)
        code, _ = self.request("POST", url, dict(ids=ids, action="undo", undo=result["undo"]))
        self.assertEqual(code, 200)
        self.assertEqual({t["id"] for t in self.state()["tasks"] if t["user_status"] == "done"}, set(ids))
        self.store.bulk(ids, "clear_done")
        self.store.commit_success(source_id=self.source_id, until=300.0, analyzed_message_ids=["m_1"],
                                  tasks=[_task("replay")], at=now_iso())
        self.assertFalse(self.state()["tasks"])
        self.assertEqual(len(self.store.list_tasks()), 2)

    def test_backup_keeps_hidden_rows_but_only_validates_visible_tasks_in_state(self):
        import sqlite3
        from contextlib import closing
        from unittest.mock import patch
        from notice_app.backup import create_backup, validate

        self.store.bulk(["t_done"], "done")
        self.store.bulk(["t_done"], "clear_done")
        with patch.dict("os.environ", {"NOTICE_BACKUP_DIR": ""}):
            backup = create_backup(self.store.path)
            with closing(sqlite3.connect(str(backup))) as db:
                validate(db)
                self.assertEqual(db.execute("SELECT task_id FROM cleared_tasks").fetchone()[0], "t_done")
                for tasks in ([], [{"id": "t_done"}], [{"id": "t_review"}] * 2):
                    with patch("notice_app.server.build_state", return_value={"tasks": tasks}):
                        with self.assertRaisesRegex(ValueError, "可见任务"):
                            validate(db)
            self.store.bulk(["t_review"], "dismissed")
            with closing(sqlite3.connect(str(create_backup(self.store.path)))) as db:
                validate(db)
                self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT count(*) FROM tasks WHERE user_status='dismissed'").fetchone()[0], 1)

    def test_static_health_and_state_shape(self):
        status, html = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("通知助手".encode("utf-8"), html)
        self.assertIn("app.js".encode("utf-8"), html)
        self.assertIn(b'id="intro"', html)
        status, intro = self.request("GET", "/assets/intro.js")
        self.assertEqual(status, 200)
        self.assertIn(b"createDaybookIntro", intro)
        status, js = self.request("GET", "/assets/app.js")
        self.assertEqual(status, 200)
        self.assertIn(b"POLL_MS", js)
        status, theme_js = self.request("GET", "/assets/theme.js")
        self.assertEqual(status, 200)
        self.assertIn(b"window.NoticeTheme", theme_js)
        self.assertIn(b"orbit", theme_js)
        status, theme_css = self.request("GET", "/assets/theme.css")
        self.assertEqual(status, 200)
        self.assertIn(b'html[data-theme="blue"]', theme_css)
        self.assertIn(b".theme-option", theme_css)
        status, health = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

        state = self.state()
        self.assertTrue(state["ok"])
        self.assertEqual(len(state["tasks"]), 2)
        self.assertEqual(len(state["sources"]), 1)
        self.assertEqual(state["settings"]["web_url"], f"http://127.0.0.1:{self.port}")
        self.assertEqual(state["autostart"]["installed"], True)
        self.assertEqual(state["usage_today"]["total_tokens"], 120)
        source = state["sources"][0]
        self.assertEqual(source["platform_label"], "微信")
        self.assertEqual(source["status"], "ok")
        review = next(task for task in state["tasks"] if task["id"] == "t_review")
        self.assertEqual(review["display_status"], "needs_review")
        self.assertIn("没有提供原文证据", review["review_reasons"])

    def test_status_snooze_confirm_deadline_and_reopen(self):
        status, payload = self.request("POST", "/api/tasks/t_done/status", {"status": "done"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["user_status"], "done")
        self.assertEqual(payload["task"]["display_status"], "done")
        state = self.state()
        done_task = next(task for task in state["tasks"] if task["id"] == "t_done")
        self.assertEqual(done_task["user_status"], "done")

        self.assertEqual(self.request("POST", "/api/tasks/t_done/status", {"status": "open"})[0], 200)
        self.store.override_deadline("t_done", (datetime.now(timezone.utc) + timedelta(days=3)).isoformat())
        status, payload = self.request("POST", "/api/tasks/t_done/snooze", {"hours": 24})
        self.assertEqual(status, 200)
        self.assertTrue(payload["task"]["snoozed_until"])
        state = self.state()
        done_task = next(task for task in state["tasks"] if task["id"] == "t_done")
        self.assertEqual(done_task["user_status"], "open")
        self.assertTrue(done_task["snooze_active"])
        status, payload = self.request("POST", "/api/tasks/t_done/snooze", {"clear": True})
        self.assertEqual(status, 200)
        self.assertIsNone(payload["task"]["snoozed_until"])
        state = self.state()
        done_task = next(task for task in state["tasks"] if task["id"] == "t_done")
        self.assertFalse(done_task["snooze_active"])

        status, payload = self.request("POST", "/api/tasks/t_review/confirm", {"confirmed": True})
        self.assertEqual(status, 200)
        self.assertTrue(payload["task"]["review_confirmed"])
        self.assertEqual(payload["task"]["display_status"], "must_do")
        state = self.state()
        review = next(task for task in state["tasks"] if task["id"] == "t_review")
        self.assertEqual(review["display_status"], "must_do")

        status, payload = self.request(
            "POST", "/api/tasks/t_review/deadline", {"at": "2026-12-29T09:00:00+08:00"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["deadline"]["at"], "2026-12-29T09:00:00+08:00")

        status, payload = self.request("POST", "/api/tasks/t_done/status", {"status": "dismissed"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["user_status"], "dismissed")
        self.assertIsNone(payload["task"]["snoozed_until"])
        status, payload = self.request("POST", "/api/tasks/t_done/status", {"status": "open"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["user_status"], "open")

    def test_dismissed_records_stay_in_store_only_and_mixed_reminders_are_redacted(self):
        from notice_app import journal
        journal.push(self.store, "个人提醒", "不再显示", True, [["t_done", None]])
        journal.push(self.store, "汇总", "不再显示", True, [["t_done", None], ["t_review", None]])
        self.store.set_meta("last_digest", "汇总\n不再显示")
        self.assertEqual(self.request("POST", "/api/tasks/t_done/status", {"status": "dismissed"})[0], 200)
        for _ in range(2):
            state = self.state()
            self.assertNotIn("t_done", [t["id"] for t in state["tasks"]])
            self.assertNotIn("不再显示", str(state["reminders"]))
            self.assertEqual(state["reminders"]["inbox"][0]["items"], [["t_review", None]])
        self.assertEqual(self.store.get_task("t_done")["user_status"], "dismissed")
        self.assertEqual(self.request("POST", "/api/tasks/t_done/status", {"status": "open"})[0], 200)
        self.assertIn("t_done", [t["id"] for t in self.state()["tasks"]])

    def test_wechat_reading_theme_roundtrip(self):
        endpoint = "/api/desktop/reading-theme"
        self.assertEqual(self.state()["wechat"]["reading_theme"], "rhine")
        for name in ("garden", "tide", "farwave", "orbit", "folio", "blue", "rhine"):
            self.assertEqual(self.request("POST", endpoint, {"theme": name})[0], 200)
            self.assertEqual(self.state()["wechat"]["reading_theme"], name)
        for invalid in ("unknown", ["blue"], None):
            self.assertEqual(self.request("POST", endpoint, {"theme": invalid})[0], 400)
        self.assertEqual(self.state()["wechat"]["reading_theme"], "rhine")

    def test_reminder_schedule_roundtrip_and_validation(self):
        endpoint = "/api/reminders/schedule"
        current = self.state()["reminders"]
        self.assertEqual(current["defaults"], current["schedule"])
        rule = dict(current["schedule"], deadline_minutes=[180, 15], event_minutes=[60, 10],
                    plan_minutes=20, digest_time="18:25", quiet_start="21:20", quiet_end="06:40")
        self.assertEqual(self.request("POST", endpoint, {"schedule": rule})[0], 200)
        for bad in ({"digest_time": "22:00"}, {"quiet_start": "25:00"}, {"plan_minutes": True},
                    {"deadline_minutes": [30, 30]}, {"event_minutes": [45, 60]}, {"quiet_end": "21:20"},
                    {"day": 8}, {"digest_enabled": "yes"}, {"offline_minutes": 0}, {"lookback_hours": 73}):
            self.assertEqual(self.request("POST", endpoint, {"schedule": {**rule, **bad}})[0], 400, bad)
        self.assertEqual(self.state()["reminders"]["schedule"], rule)
        self.assertEqual(self.state()["reminders"]["quiet_hours"], "21:20-06:40")

    def test_read_briefing_only_acknowledges_listed_tokens(self):
        self.store.override_deadline("t_done", (datetime.now(SHANGHAI) + timedelta(hours=2)).isoformat())
        brief = self.state()["briefing"]
        token = next(x["token"] for x in brief["items"] if x["task_id"] == "t_done")
        self.assertEqual(self.request("POST","/api/briefing/read",{"tokens":"all"})[0],400)
        status, body = self.request("POST","/api/briefing/read",{"tokens":[token]})
        self.assertEqual((status,body["read"]), (200,1))
        self.assertEqual(self.state()["briefing"]["unread"],brief["unread"]-1)
        self.assertEqual(self.store.get_task("t_done")["user_status"], "open")
        self.assertEqual(self.worker.triggers,0)

    def test_manual_sync_trigger_and_validation_errors(self):
        status, payload = self.request("POST", "/api/sync", {})
        self.assertEqual(status, 202)
        self.assertTrue(payload["ok"])
        self.assertEqual(self.worker.triggers, 1)
        status, payload = self.request("POST", "/api/tasks/t_done/status", {"status": "bogus"})
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])
        status, payload = self.request("POST", "/api/tasks/missing/status", {"status": "done"})
        self.assertEqual(status, 404)
        status, payload = self.request("POST", "/api/tasks/t_done/snooze", {"until": "not-a-date"})
        self.assertEqual(status, 400)
        status, payload = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        status, payload = self.request("GET", "/assets/../.env")
        self.assertEqual(status, 404)

    def test_managed_group_lifecycle(self):
        for platform in ("wechat", "qq"):
            path = "/api/" + platform + "/group/"
            args = dict(name="演示通知群", account="12345678", room="5678901")
            code, response = self.request("POST", path+"add", args)
            self.assertEqual(code, 200, response)
            sid = response["source_id"]
            other = "qq" if platform == "wechat" else "wechat"
            self.assertEqual(self.request("POST", "/api/"+other+"/group/delete", dict(id=sid))[0],400)
            self.assertEqual(self.request("POST", path+"toggle", dict(id=sid,enabled=False))[0],200)
            self.assertFalse(self.store.get_source(sid)["enabled"])
            self.assertEqual(self.request("POST", path+"rename", dict(id=sid,name="新群名"))[0],200)
            self.assertEqual(self.store.get_source(sid)["conversation_name"], "新群名")
            self.store.set_meta(f"capture:{sid}", "marker")
            self.assertEqual(self.request("POST", path+"delete", dict(id=sid))[0],200)
            self.assertIsNone(self.store.get_source(sid))
            self.assertNotIn(sid, [s["id"] for s in self.state()["sources"]])
            args["name"]="新群名"
            code, response=self.request("POST", path+"add", args)
            self.assertEqual(response["source_id"],sid)
            self.assertTrue(self.store.get_source(sid)["enabled"])
            self.assertEqual(self.store.get_meta(f"capture:{sid}"), "marker")
        self.assertEqual(self.request("POST",path+"add",dict(name="演示",room="坏号码"))[0],400)

    def test_wechat_whitelist_add_toggle_rename_without_waking_capture(self):
        code, payload = self.request("POST", "/api/wechat/group/add", {"name": " 新视觉群 "})
        self.assertEqual(code, 200)
        source_id = payload["source_id"]
        source = next(s for s in self.state()["sources"] if s["id"] == source_id)
        self.assertTrue(source["visual"])
        self.assertEqual(source["platform_label"], "微信视觉")
        self.assertTrue(source["enabled"])
        self.assertEqual(self.state()["wechat"]["total"], 1)
        self.assertEqual(self.state()["wechat"]["enabled"], 1)
        self.assertEqual(self.worker.triggers, 0)

        code, _ = self.request("POST", "/api/wechat/group/toggle", {"id": source_id, "enabled": False})
        self.assertEqual(code, 200)
        self.assertFalse(next(s for s in self.state()["sources"] if s["id"] == source_id)["enabled"])
        self.assertEqual(self.worker.triggers, 0)

        code, payload = self.request("POST", "/api/wechat/group/rename", {"id": source_id, "name": "改名后的群"})
        self.assertEqual(code, 200)
        self.assertEqual(payload["name"], "改名后的群")
        self.assertEqual(next(s for s in self.state()["sources"] if s["id"] == source_id)["conversation_name"], "改名后的群")
        self.assertEqual(self.worker.triggers, 0)

        for path, body in [
            ("/api/wechat/group/add", {"name": ""}),
            ("/api/wechat/group/toggle", {"id": source_id, "enabled": "yes"}),
            ("/api/wechat/group/toggle", {"id": 1, "enabled": True}),
            ("/api/wechat/group/rename", {"id": source_id, "name": "多\n行"}),
        ]:
            code, payload = self.request("POST", path, body)
            self.assertEqual(code, 400, (path, payload))

    def test_visual_stop_calls_worker(self):
        self.runtime.update(syncing=True)
        code, payload = self.request("POST", "/api/visual/stop", {})
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["stopping"])
        self.assertEqual(self.worker.stop_calls, 1)

    def test_cross_site_requests_and_form_posts_blocked(self):
        for headers, expected in [({"Origin": "https://example.org"}, 403),
                                  ({"Host": "example.org"}, 403),
                                  ({"Content-Type": "text/plain"}, 415)]:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                conn.request("POST", "/api/sync", body="{}", headers={"Content-Type": "application/json", **headers})
                response = conn.getresponse()
                response.read()
                self.assertEqual(response.status, expected)
            finally:
                conn.close()
        self.assertEqual(self.worker.triggers, 0)

    def test_snooze_respects_deadline(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.store.override_deadline("t_done", (now + timedelta(hours=4)).isoformat())
        code, payload = self.request("POST", "/api/tasks/t_done/snooze", {"hours": 24})
        self.assertEqual(code, 200)
        self.assertEqual(datetime.fromisoformat(payload["task"]["snoozed_until"]), now + timedelta(hours=3))
        self.store.override_deadline("t_done", (now + timedelta(minutes=30)).isoformat())
        self.assertEqual(self.request("POST", "/api/tasks/t_done/snooze", {"hours": 24})[0], 400)

    def test_post_body_is_consumed_for_keepalive_connections(self):
        # Browser fetch() reuses one HTTP/1.1 connection. A POST body that the
        # handler never reads would corrupt the next GET ("{}GET ...").
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("POST", "/api/sync", body="{}", headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 202)
            connection.request("GET", "/api/state")
            response = connection.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            self.assertEqual(response.status, 200)
            self.assertTrue(payload["ok"])
        finally:
            connection.close()

    def test_manual_natural_language_entry_creates_task(self):
        from unittest.mock import patch

        from tests.helpers import FakeDeepSeek

        def builder(payload, call):
            now = datetime.fromisoformat(payload["now"])
            due = (now + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
            return [{
                "category": "must_do",
                "title": "交报告",
                "action": "把报告发给老师",
                "steps": [],
                "deadline": {"raw": "明天下午5点前", "local": due.isoformat(), "precision": "datetime"},
                "event_start": None,
                "relevance_reason": "",
                "confidence": 0.9,
                "evidence": [],
                "uncertainties": [],
            }]

        fake = FakeDeepSeek(builder)
        with patch("notice_app.server.DeepSeekClient", return_value=fake):
            status, payload = self.request(
                "POST", "/api/tasks/manual", {"text": "明天下午5点前交报告"}
            )
        self.assertEqual(status, 201)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["created"], 1)
        self.assertEqual(fake.calls, 1)
        task = next(t for t in self.state()["tasks"] if t["title"] == "交报告")
        self.assertEqual(task["display_status"], "must_do")
        self.assertEqual(task["evidence"][0]["platform"], "manual")
        self.assertTrue(task["evidence"][0]["verified"])

    def test_manual_entry_validation_and_model_failure_fallback(self):
        from unittest.mock import patch

        status, payload = self.request("POST", "/api/tasks/manual", {"text": "  "})
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

        class Broken:
            def complete(self, system_prompt, user_prompt):
                raise RuntimeError("network down")

        with patch("notice_app.server.DeepSeekClient", return_value=Broken()):
            status, payload = self.request(
                "POST", "/api/tasks/manual", {"text": "周末整理一下书架"}
            )
        self.assertEqual(status, 201)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["fallback"])
        self.assertEqual(payload["created"], 1)
        task = next(t for t in self.state()["tasks"] if t["action"] == "周末整理一下书架")
        self.assertEqual(task["display_status"], "needs_review")

    def test_full_edit_records_history_and_natural_language_time_recurrence(self):
        from unittest.mock import patch

        from tests.helpers import FakeJSONModel

        status, payload = self.request("POST", "/api/tasks/t_done/edit", {
            "title": "提交材料", "action": "把材料交给辅导员", "steps": ["打印", "签字"],
            "time_text": "",
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["title"], "提交材料")
        self.assertEqual(payload["task"]["steps"], ["打印", "签字"])
        task = next(t for t in self.state()["tasks"] if t["id"] == "t_done")
        self.assertEqual(task["history"][0]["kind"], "user_edit")
        self.assertEqual(task["history"][0]["detail"]["changes"]["title"][1], "提交材料")

        def builder(payload_in, call):
            now = datetime.fromisoformat(payload_in["now"])
            days = (3 - now.isoweekday()) % 7 or 7
            due = (now + timedelta(days=days)).replace(hour=17, minute=0, second=0, microsecond=0)
            return {
                "deadline": {"raw": "每周三17:00", "local": due.isoformat(), "precision": "datetime"},
                "recurrence": {"freq": "weekly", "weekday": 3, "time": "17:00", "precision": "datetime", "raw": "每周三17:00"},
            }

        fake = FakeJSONModel(builder)
        with patch("notice_app.server.DeepSeekClient", return_value=fake):
            status, payload = self.request("POST", "/api/tasks/t_done/edit", {
                "title": "提交材料", "action": "把材料交给辅导员", "steps": ["打印", "签字"],
                "time_text": "改到每周三17:00",
            })
        self.assertEqual(status, 200, payload)
        task = payload["task"]
        self.assertEqual(task["recurrence_label"], "每周三 17:00")
        self.assertEqual(task["recurrence"]["weekday"], 3)
        self.assertEqual(task["recurrence"]["series_id"], "t_done")
        self.assertEqual(fake.calls, 1)
        task = next(t for t in self.state()["tasks"] if t["id"] == "t_done")
        self.assertEqual(task["history"][0]["kind"], "user_edit")
        self.assertIn("deadline", task["history"][0]["detail"]["changes"])
        self.assertIn("recurrence", task["history"][0]["detail"]["changes"])

    def test_completing_recurring_task_generates_next_and_undo_removes_it(self):
        due = datetime(2026, 12, 26, 17, 0, tzinfo=timezone(timedelta(hours=8)))
        self.store.save_manual_tasks([_task(
            "t_recurring",
            title="每周值班",
            action="值班",
            steps=[],
            deadline={"raw": "每周六17:00", "at": due.isoformat(), "precision": "datetime"},
            event_start=None,
            evidence=[],
            recurrence={
                "freq": "weekly", "weekday": due.isoweekday(), "time": "17:00",
                "precision": "datetime", "raw": "每周六17:00",
            },
        )])
        saved = next(t for t in self.state()["tasks"] if t["id"] == "t_recurring")
        self.assertEqual(saved["recurrence_label"], "每周六 17:00")
        before = {t["id"] for t in self.state()["tasks"]}
        status, payload = self.request("POST", "/api/tasks/t_recurring/status", {"status": "done"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["user_status"], "done")
        nxt = payload["next_task"]
        self.assertIsNotNone(nxt)
        self.assertNotIn(nxt["id"], before)
        self.assertEqual(nxt["user_status"], "open")
        self.assertEqual(nxt["title"], "每周值班")
        self.assertEqual(nxt["recurrence"]["series_id"], "t_recurring")
        self.assertGreater(nxt["deadline"]["at"], due.isoformat())
        self.assertEqual(len(self.state()["tasks"]), len(before) + 1)

        status, payload = self.request("POST", "/api/tasks/t_recurring/status", {"status": "open"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["user_status"], "open")
        self.assertIsNone(self.store.get_task(nxt["id"]))
        self.assertEqual(len(self.state()["tasks"]), len(before))

    def _manual_event(self, task_id: str, at: str) -> dict:
        evidence = {
            "message_id": "manual_habit",
            "quote": "值班",
            "verified": True,
            "platform": "manual",
            "conversation_id": "manual",
            "conversation_name": "手动录入",
            "sender_name": "我",
            "timestamp": "2026-12-24T20:00:00+08:00",
            "is_self": True,
        }
        return _task(
            task_id, status="event", category="event", title="值班", action="值班",
            steps=[], deadline=None,
            event_start={"raw": "周三 20:00 值班", "at": at, "precision": "datetime"},
            evidence=[evidence], relevance_reason="用户手动录入",
        )

    def test_habit_suggestion_accept_sets_weekly_recurrence(self):
        self.store.save_manual_tasks([
            self._manual_event("habit_old", "2026-12-30T20:00:00+08:00"),
            self._manual_event("habit_new", "2027-01-06T20:00:00+08:00"),
        ])
        state = self.state()
        suggestions = [s for s in state["habit_suggestions"] if s["title"] == "值班"]
        self.assertEqual(len(suggestions), 1)
        suggestion = suggestions[0]
        self.assertEqual(suggestion["weekday"], 3)
        self.assertEqual(suggestion["task_id"], "habit_new")
        status, payload = self.request("POST", "/api/habits/accept", {"task_id": suggestion["task_id"]})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["task"]["recurrence_label"], "每周三 20:00")
        self.assertEqual(payload["task"]["recurrence"]["series_id"], "habit_new")
        self.assertEqual([s for s in self.state()["habit_suggestions"] if s["title"] == "值班"], [])

    def test_habit_suggestion_can_be_dismissed(self):
        self.store.save_manual_tasks([
            self._manual_event("habit_old2", "2026-12-30T20:00:00+08:00"),
            self._manual_event("habit_new2", "2027-01-06T20:00:00+08:00"),
        ])
        suggestion = next(s for s in self.state()["habit_suggestions"] if s["title"] == "值班")
        status, payload = self.request("POST", "/api/habits/dismiss", {"key": suggestion["key"]})
        self.assertEqual(status, 200, payload)
        self.assertEqual([s for s in self.state()["habit_suggestions"] if s["title"] == "值班"], [])

    def test_capacity_forecast_and_prepone_endpoint(self):
        target = datetime.now(SHANGHAI).date() + timedelta(days=3)
        at = datetime(target.year, target.month, target.day, 17, 0, tzinfo=SHANGHAI)
        tasks = [
            _task(f"cap{i}", title=f"容量测试{i}", action="测试", steps=[], deadline={
                "raw": "测试", "at": at.isoformat(), "precision": "datetime",
            })
            for i in range(1, 4)
        ]
        self.store.save_manual_tasks(tasks)
        state = self.state()
        self.assertEqual(len(state["capacity"]), 7)
        forecast = state["capacity_forecast"]
        self.assertEqual(len(forecast), 7)
        self.assertEqual(forecast[0]["date"], (datetime.now(SHANGHAI).date() + timedelta(days=1)).isoformat())
        self.assertTrue(all(not day["is_today"] for day in forecast))
        day = next(d for d in state["capacity"] if d["date"] == target.isoformat())
        self.assertEqual(day["deadline_count"], 3)
        self.assertEqual(day["weather"], "暴雨预警")
        self.assertTrue(day["overloaded"])
        self.assertEqual(len(day["items"]), 3)
        status, payload = self.request("POST", "/api/tasks/cap1/prepone", {"days": 2})
        self.assertEqual(status, 200, payload)
        self.assertEqual(
            payload["task"]["deadline"]["at"], at.isoformat(timespec="seconds"))
        self.assertEqual(
            payload["task"]["plan"]["at"],
            (at - timedelta(days=2)).isoformat(timespec="seconds"),
        )
        day = next(d for d in self.state()["capacity"] if d["date"] == target.isoformat())
        self.assertEqual(day["deadline_count"], 2)
        self.assertEqual(day["weather"], "小雨")

    def test_capacity_minutes_show_unscheduled_prep_estimates_without_deadlines(self):
        start = (datetime.now(SHANGHAI) + timedelta(days=3)).replace(microsecond=0)
        events = []
        for event_id, title in (
            ("cap_prep_exam", "容量复习考试"),
            ("cap_prep_tutor", "容量家教"),
            ("cap_prep_interview", "容量面试"),
        ):
            events.append(_task(
                event_id, status="event", category="event", title=title, action=title,
                steps=[], deadline=None,
                event_start={"raw": title, "at": start.isoformat(), "precision": "datetime"},
                evidence=[], relevance_reason="容量分钟测试",
            ))
        self.store.save_manual_tasks(events)
        before = self.state()
        before_today = before["capacity"][0]
        before_forecast = before["capacity_forecast"]

        # 180 (exam) + 45 (tutoring) + 60 (interview) = 285 estimate minutes.
        for event_id, template in (
            ("cap_prep_exam", "exam"),
            ("cap_prep_tutor", "tutoring"),
            ("cap_prep_interview", "interview"),
        ):
            status, body = self.request("POST", f"/api/tasks/{event_id}/prepare", {"template": template})
            self.assertEqual(status, 200, body)
            self.assertTrue(body["created"])

        state = self.state()
        today = state["capacity"][0]
        self.assertEqual(today["pending_minutes"], before_today["pending_minutes"] + 285)
        self.assertEqual(today["scheduled_minutes"], before_today["scheduled_minutes"])
        self.assertEqual(today["used_minutes"], today["fixed_minutes"] + today["scheduled_minutes"] + today["pending_minutes"])
        self.assertEqual(today["official_count"], before_today["official_count"])
        self.assertEqual(today["deadline_count"], before_today["deadline_count"])
        self.assertEqual(today["prep_count"], before_today["prep_count"] + 3)
        self.assertNotIn(today["weather"], ("晴",))
        self.assertTrue(today["overloaded"])
        pending_items = [item for item in today["items"] if item["id"].startswith("prep_cap_prep_")]
        self.assertEqual(len(pending_items), 3)
        self.assertEqual(sorted(item["minutes"] for item in pending_items), [45, 60, 180])
        self.assertTrue(all(item["kinds"] == ["prep"] for item in pending_items))
        self.assertTrue(all(item["minutes_kind"] == "pending" for item in pending_items))
        self.assertTrue(all(item["deadline"] is None for item in pending_items))
        # The three estimates belong to today only; tomorrow's forecast is not
        # inflated and the original event still keeps its own date untouched.
        self.assertEqual(
            state["capacity_forecast"][0]["pending_minutes"],
            before_forecast[0]["pending_minutes"],
        )
        event_day = next(day for day in state["capacity"] if day["date"] == start.date().isoformat())
        before_event_day = next(day for day in before["capacity"] if day["date"] == start.date().isoformat())
        self.assertEqual(event_day["event_count"], before_event_day["event_count"])
        self.assertEqual(event_day["pending_minutes"], 0)
        self.assertTrue({"cap_prep_exam", "cap_prep_tutor", "cap_prep_interview"}
                        <= {item["id"] for item in event_day["items"]})
        created = [task for task in state["tasks"] if task["id"].startswith("prep_cap_prep_")]
        self.assertEqual(len(created), 3)
        self.assertTrue(all(task["deadline"] is None for task in created))
        self.assertTrue(all(task["prep_for"]["estimated_minutes"] > 0 for task in created))

    def test_preparation_for_fixed_event_is_separate_and_validated(self):
        when = (datetime.now(SHANGHAI)+timedelta(days=4)).replace(microsecond=0)
        event = _task("event_plan",status="event",category="event",title="固定考试",
                      deadline=None,event_start={"at":when.isoformat(),"precision":"datetime","raw":"考试"})
        self.store.save_manual_tasks([event])
        status, body = self.request("POST","/api/tasks/event_plan/prepone",{"days":2,"minutes":90})
        self.assertEqual(status,200,body)
        task = body["task"]
        self.assertIsNone(task["deadline"])
        self.assertEqual(task["event_start"],event["event_start"])
        self.assertEqual(task["plan_info"]["latest"],(when-timedelta(minutes=90)).isoformat())
        days = self.state()["capacity"]
        self.assertTrue(any(x["id"]=="event_plan" and x["kinds"]==["plan"] for x in days[2]["items"]))
        self.assertTrue(any(x["id"]=="event_plan" and x["kinds"]==["event"] for x in days[4]["items"]))
        for plan in ({"at":(when-timedelta(minutes=20)).isoformat(),"minutes":21},
                     {"at":when.isoformat()}, {"at":"bad"}, {"clear":"yes"},
                     {"at":task["plan"]["at"],"expected_limit":"stale"}):
            self.assertEqual(self.request("POST","/api/tasks/event_plan/plan",plan)[0],400)
        self.assertEqual(self.store.get_task("event_plan")["plan"],task["plan"])
        status, body = self.request("POST","/api/tasks/event_plan/plan",{"clear":True})
        self.assertEqual(body["task"]["plan"],{})
        self.assertEqual(body["task"]["event_start"],event["event_start"])

    def test_state_detects_conflict_with_earlier_deadline(self):
        start = (datetime.now(SHANGHAI)+timedelta(days=2)).replace(microsecond=0)
        self.store.override_deadline("t_done",(start+timedelta(hours=4)).isoformat())
        status, body = self.request("POST","/api/tasks/t_done/plan",{"at":start.isoformat(),"minutes":90})
        self.assertEqual(status,200,body)
        self.store.override_deadline("t_done",(start+timedelta(hours=1)).isoformat())
        data = self.state()
        self.assertTrue(next(t for t in data["tasks"] if t["id"]=="t_done")["plan_info"]["conflict"])
        self.assertTrue(next(t for t in data["briefing"]["items"] if t["task_id"]=="t_done")["conflict"])

    def test_light_state_history_etag_and_undo_edit(self):
        status, light = self.request("GET", "/api/state?light=1")
        self.assertEqual(status, 200)
        self.assertTrue(light["tasks"])
        self.assertTrue(all("history" not in task for task in light["tasks"]))
        self.assertTrue(all("history_count" in task for task in light["tasks"]))
        status, payload = self.request("POST", "/api/tasks/t_done/edit", {
            "title": "临时改了标题", "action": "提交申请表", "steps": [], "time_text": "",
        })
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["changed"])
        edit_id = payload["edit_id"]
        self.assertIsInstance(edit_id, int)
        status, history = self.request("GET", "/api/tasks/t_done/history")
        self.assertEqual(status, 200)
        self.assertEqual(history["history"][0]["kind"], "user_edit")
        status, payload = self.request("POST", "/api/tasks/t_done/undo-edit", {"edit_id": edit_id})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["task"]["title"], "提交申请表")

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = f"http://127.0.0.1:{self.port}/api/state?light=1"
        with opener.open(urllib.request.Request(url), timeout=5) as response:
            etag = response.headers["ETag"]
            response.read()
        conditional = urllib.request.Request(url)
        conditional.add_header("If-None-Match", etag)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            opener.open(conditional, timeout=5)
        self.assertEqual(caught.exception.code, 304)
        caught.exception.close()

    def test_backup_api_lists_created_backup(self):
        status, payload = self.request("POST", "/api/backups/create", {})
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["backup"].startswith("notice_assistant-"))
        status, listing = self.request("GET", "/api/backups")
        self.assertEqual(status, 200)
        self.assertTrue(any(entry["name"] == payload["backup"] for entry in listing["backups"]))

    def test_worker_unavailable_errors_are_distinct_and_health_reports_phase(self):
        self.ctx.worker = None
        self.ctx.runtime.update(phase="no_worker", worker_running=False)
        status, payload = self.request("POST", "/api/sync", {})
        self.assertEqual(status, 503)
        self.assertEqual(payload["code"], "worker_disabled")
        self.assertIn("--no-worker", payload["error"])
        self.assertNotIn("请用 daemon 模式运行", payload["error"])
        status, stopped = self.request("POST", "/api/visual/stop", {})
        self.assertEqual(status, 503)
        self.assertEqual(stopped["code"], "worker_disabled")
        status, health = self.request("GET", "/api/health")
        self.assertEqual((health["phase"], health["worker_running"]), ("no_worker", False))
        self.ctx.runtime.update(phase="stopped", last_error="配置错误，暂停同步：坏配置")
        status, payload = self.request("POST", "/api/sync", {})
        self.assertEqual(status, 503)
        self.assertEqual(payload["code"], "config_error")
        self.assertIn("坏配置", payload["error"])
        self.ctx.runtime.update(phase="starting", last_error=None)
        status, payload = self.request("POST", "/api/sync", {})
        self.assertEqual(status, 503)
        self.assertEqual(payload["code"], "worker_unavailable")


if __name__ == "__main__":
    unittest.main()
