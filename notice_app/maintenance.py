"""Local-only health checks. Never starts or schedules chat collection."""
import logging
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from .backup import create_backup, maybe_daily_backup
from .store import SHANGHAI


def audit(store):
    problems = []
    with store._lock:
        db = store.conn
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
            problems.append("数据库校验异常")
        if db.execute("SELECT 1 FROM app_meta a LEFT JOIN tasks t ON t.id=substr(a.key,6) WHERE a.key LIKE 'plan:%' AND t.id IS NULL").fetchone():
            problems.append("存在无对应事项的计划")
        if db.execute("SELECT 1 FROM app_meta WHERE key LIKE 'quarantine:%'").fetchone():
            problems.append("有隔离记录，请核对任务及群进度")
        seen = set()
        for task in store.list_tasks():
            plan = task.get("plan") or {}
            if plan.get("at"):
                try:
                    at = datetime.fromisoformat(plan["at"])
                    if not at.tzinfo or any(at > datetime.fromisoformat(t["at"]) for t in
                            (task.get("deadline"), task.get("event_start")) if t and t.get("at")):
                        problems.append("计划时间需核对")
                except (TypeError, ValueError):
                    problems.append("计划格式异常")
            if task["user_status"] != "open":
                continue
            for e in task["evidence"]:
                if not e.get("verified"):
                    continue
                key = (e.get("platform"),e.get("conversation_id"),task["title"],(task.get("deadline") or {}).get("at"),(task.get("event_start") or {}).get("at"))
                if key in seen:
                    problems.append("可能有同群重复事项")
                seen.add(key)
                if e.get("platform") in ("qq","wechat") and not db.execute("SELECT 1 FROM messages WHERE id=?", (e.get("message_id"),)).fetchone():
                    problems.append("部分原始消息缺失，请参考已保存的证据")
                break
    return sorted(set(problems))


def prune_cache(folder):
    # Only expire the parser's own content-addressed responses.
    folder = Path(folder)
    if folder.resolve() != Path(".cache/notice_parser").resolve() or not folder.is_dir():
        return
    for file in folder.glob("*.json"):
        if re.fullmatch("[0-9a-f]{64}.json", file.name) and file.stat().st_mtime < time.time()-90*86400:
            file.unlink(missing_ok=True)


class Maintenance(threading.Thread):
    def __init__(self, store, runtime, worker, reminders, settings):
        super().__init__(daemon=True, name="notice-maintenance")
        self.store, self.runtime, self.worker = store, runtime, worker
        self.reminders, self.settings = reminders, settings
        self.halt = threading.Event()
        self.problems = []
        self.checked = None

    def tick(self, now):
        store = self.store
        warnings = []
        if self.worker and not self.worker.is_alive():
            warnings.append("同步线程已停止")
        if not self.reminders.is_alive() or time.monotonic()-self.reminders.last_tick > 180:
            warnings.append("提醒线程无响应")
        if store.get_meta("reminder_digest_failure"):
            warnings.append("合并提醒投递失败")
        if self.reminders.failures:
            warnings.append("Windows 提醒发送失败")
        day = now.date().isoformat()
        from .backup import backup_dir_for
        alert=backup_dir_for(store.path)/"rotation.alert"
        if alert.exists():
            warnings.append(alert.read_text(encoding="utf8"))
        if (now.hour,now.minute)>=(22,55):
            self.shutdown_check(now,day,warnings)
        if shutil.disk_usage(Path(store.path).parent).free < 256*1024**2:
            warnings.append("磁盘剩余不足 256 MB，已暂停自动备份")
        elif not self.runtime.snapshot().get("syncing"):
            if self.checked != day:
                self.problems = audit(store)
                maybe_daily_backup(store)
                self.checked = day
            with store._lock:
                seq = store.conn.execute("SELECT coalesce(max(id),0) FROM task_events").fetchone()[0]
            last = int(store.get_meta("backup_seq", "-1"))
            evening = (now.hour, now.minute) >= (22,45) and store.get_meta("backup_evening") != day
            if last == -1 and not evening:
                store.set_meta("backup_seq", str(seq))
            elif evening or seq-last >= 10 or seq < last:
                from .reliability import count
                try:
                    create_backup(store.path)
                except Exception:
                    count(store,backups=1)
                    raise
                count(store,backups=1,verified=1)
                store.set_meta("backup_seq", str(seq))
                if evening:
                    store.set_meta("backup_evening", day)
                    if not self.problems and not alert.exists():
                        store.cleanup_messages(keep_days=90, now=now)
                        prune_cache(self.settings.cache_dir)
        self.runtime.update(health="，".join(self.problems + warnings) or "正常")

    def shutdown_check(self,now,day,warnings):
        s=self.store
        with s._lock:
            outstanding=s.conn.execute("SELECT count(*) FROM messages WHERE analysis_status='pending'").fetchone()[0]
            checkpoints=s.conn.execute(
                "SELECT count(*) FROM app_meta WHERE key GLOB 'capture:*' OR key GLOB 'analysis:*' "
                "OR key GLOB 'visual_read_checkpoint:*'").fetchone()[0]
            if outstanding or checkpoints:
                warnings.append(f"待处理 {outstanding} 条，检查点 {checkpoints} 份，已保留")
            if s.get_meta("shutdown_check")!=day:
                s.conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                s.set_meta("shutdown_check",day)
                logging.info("evening_check pending=%s checkpoints=%s",outstanding,checkpoints)
            marker=str((day,s.conn.execute("SELECT max(id) FROM task_events").fetchone()[0],
                        s.conn.execute("SELECT max(rowid) FROM messages").fetchone()[0],outstanding,checkpoints,
                        s.conn.execute("SELECT max(last_attempt_at) FROM source_state").fetchone()[0]))
        if (now.hour,now.minute)>=(22,58) and s.get_meta("final_snapshot")!=marker:
            create_backup(s.path)
            s.set_meta("final_snapshot",marker)

    def run(self):
        while not self.halt.is_set():
            try:
                self.tick(datetime.now(SHANGHAI))
            except Exception as exc:
                logging.error("maintenance_failed kind=%s", type(exc).__name__)
                self.runtime.update(health="备份或自检失败，请检查磁盘和日志")
            self.halt.wait(60)
