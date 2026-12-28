"""Windows deadline reminders: pure candidate selection plus a small worker."""
from __future__ import annotations

import logging
import time
import os
import subprocess
import sys
import threading
import hashlib
from datetime import datetime, timedelta
from typing import Any, Callable

from .store import SHANGHAI, Store

SLOT_1H = 3600
SLOT_24H = 86400
QUIET_START = 23
QUIET_END = 8
# Windows balloon notifications are cut to these lengths by windows_notify.
# Digest batches must fit the body budget before anything is marked as sent.
BALLOON_TITLE_LIMIT = 64
BALLOON_TEXT_LIMIT = 240
DIGEST_VIEW_HINT = "打开通知助手查看全文"
NEAR_SLOTS = {"1h", "event30"}


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(SHANGHAI)


def is_quiet_time(now: datetime) -> bool:
    hour = now.astimezone(SHANGHAI).hour
    return hour >= QUIET_START or hour < QUIET_END


def _series_inactive(task: dict[str, Any]) -> bool:
    """Paused/ended series, past an end date, or past the linked event cap."""
    return (
        task.get("series_hidden") is True
        or task.get("series_state") in {"paused", "ended", "past_end", "past_event"}
    )


def _points(task):
    yield "deadline", (task.get("deadline") or {}).get("at"), "截止"
    yield "event_start", (task.get("event_start") or {}).get("at"), "开始"
    plan = task.get("plan") or {}
    study = plan.get("study",{})
    if study.get("scheduled"):
        from .insights import plan_details
        if not plan_details(task)["conflict"]:
            for part in study["parts"]:
                yield "plan", part["at"], f"准备 {part['minutes']} 分钟，"
        return
    if not plan.get("segments"):
        yield "plan", plan.get("at"), "计划"
        return
    from .insights import plan_details
    if not plan_details(task)["conflict"]:
        for i, part in enumerate(plan["segments"], 1):
            if not part.get("result"):
                yield "plan", part["at"], f"计划第 {i}/{len(plan['segments'])} 段"


def due_reminders(
    tasks: list[dict[str, Any]], now: datetime, sent_keys: set[str] | None = None
) -> list[dict[str, Any]]:
    """Select distinct reminder slots across deadlines, plans and events."""
    if is_quiet_time(now):
        return []
    sent = sent_keys or set()
    result: list[dict[str, Any]] = []
    for task in tasks:
        if task.get("user_status") != "open":
            continue
        if _series_inactive(task):
            continue
        if task.get("snoozed_until"):
            snoozed = _parse(task.get("snoozed_until"))
            if snoozed and snoozed > now:
                continue
        status = task.get("ai_status")
        if status not in {"must_do", "event"} and not (status == "needs_review" and task.get("review_confirmed")):
            continue
        for kind, point, description in _points(task):
            slots = {"deadline": [(3600,"1h","1 小时内截止"),(86400,"24h","24 小时内截止")],
                     "event_start": [(1800,"event30","30 分钟内开始"),(7200,"event120","2 小时内开始")],
                     "plan": [(0,"plan",description+"时间已到")]}[kind]
            due = _parse(point)
            if not due:
                continue
            left = (due-now).total_seconds()
            if kind == "plan":
                if left > 0 or due.date() != now.astimezone(SHANGHAI).date():
                    continue
            elif left <= 0:
                continue
            for seconds, slot, label in slots:
                if left > seconds:
                    continue
                key = f"reminder_sent:{task['id']}:{due.isoformat()}:{slot}"
                if key not in sent:
                    title = task.get("title") or "事项"
                    result.append(dict(key=key, task_id=task["id"], slot=slot, title=title, at=point,
                                       message=f"{title} · {label}（{due:%m月%d日 %H:%M}）"))
                break
    return result


def windows_notify(title: str, message: str) -> bool:
    """Show a Windows balloon notification through the built-in Forms tray icon."""

    if sys.platform != "win32":
        return False
    script = (
        "$ErrorActionPreference='Stop';"
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::Information;"
        "$n.BalloonTipTitle=$env:NOTICE_REMINDER_TITLE;"
        "$n.BalloonTipText=$env:NOTICE_REMINDER_TEXT;"
        "$n.Visible=$true;"
        "$n.ShowBalloonTip(8000);"
        "Start-Sleep -Seconds 9;"
        "$n.Dispose()"
    )
    env = os.environ.copy()
    env["NOTICE_REMINDER_TITLE"] = title[:BALLOON_TITLE_LIMIT]
    env["NOTICE_REMINDER_TEXT"] = message[:BALLOON_TEXT_LIMIT]
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            close_fds=True, timeout=20, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _one_line(value):
    return " ".join(str(value or "").split())


def _digest_entry_text(task, at, field, label, extra, now):
    """Render one complete item, never cutting through a title or its time.

    Normal entries keep the whole title. An entry that cannot fit the Windows
    balloon gets a compact form that still carries the time, a title prefix
    and a pointer to the in-app task list for the full wording.
    """
    title = _one_line(task.get("title")) or "事项"
    prefix = f"{at:%m/%d %H:%M} "
    done = "已" if at <= now and field != "plan" else ""
    label = _one_line(label)
    full = f"{prefix}{title}{done}{label}{extra}"
    if len(full) <= BALLOON_TEXT_LIMIT:
        return full
    tail = f"{done}{label} · {DIGEST_VIEW_HINT}"
    budget = BALLOON_TEXT_LIMIT - len(prefix) - len(tail)
    if budget < 2:
        tail = f"{done}{label} · 查看通知助手"
        budget = BALLOON_TEXT_LIMIT - len(prefix) - len(tail)
    if budget < 2:
        return prefix + "… · 查看通知助手"
    clipped = title if len(title) <= budget else title[:budget - 1] + "…"
    return prefix + clipped + tail


def _digest_entries(tasks, now, last, sent):
    evening = (22,30) <= (now.hour,now.minute) < (23,0)
    missed = last and now-last >= timedelta(minutes=5)
    if is_quiet_time(now) or not (evening or missed):
        return [], evening
    key = "reminder_sent:evening:"+str(now.date())
    entries = []
    tomorrow = (now+timedelta(days=1)).replace(hour=0,minute=0,second=0,microsecond=0)
    for task in tasks:
        if task.get("user_status")!="open" or (task.get("ai_status")=="needs_review" and not task.get("review_confirmed")):
            continue
        if _series_inactive(task):
            continue
        snoozed = _parse(task.get("snoozed_until"))
        if snoozed and snoozed>now:
            continue
        for field, point, label in _points(task):
            slots = {"deadline":[(86400,"24h"),(3600,"1h")],
                     "event_start":[(7200,"event120"),(1800,"event30")],
                     "plan":[(0,"plan")]}[field]
            at=_parse(point)
            if not at:
                continue
            revision=repr((task["id"],field,at.isoformat(),task["title"],task.get("action"),task.get("steps")))
            digest_hash=hashlib.sha256(revision.encode()).hexdigest()[:24]
            slot_key=key+":"+digest_hash
            upcoming=evening and slot_key not in sent and now < at <= tomorrow+timedelta(hours=12)
            lost=[]
            if missed:
                for seconds,slot in slots:
                    moment=at-timedelta(seconds=seconds)
                    marker=f"reminder_sent:{task['id']}:{at.isoformat()}:{slot}"
                    if max(last,now-timedelta(hours=36))<moment<=now and marker not in sent and (not snoozed or snoozed<=moment):
                        lost.append((slot,marker))
            seen_key=None
            if lost:
                lost_hash=hashlib.sha256(
                    (digest_hash+"|"+"|".join(sorted(marker for _slot,marker in lost))).encode()
                ).hexdigest()[:24]
                seen_key=f"reminder_sent:digest_lost:{now.date().isoformat()}:{lost_hash}"
                if seen_key in sent:
                    lost=[]
            if not upcoming and not lost:
                continue
            covered=set()
            if upcoming:
                covered.add(slot_key)
            if lost:
                covered.add(seen_key)
            for slot,marker in lost:
                # Keep the independent 1h / 30 min reminder for an item that
                # is still actionable now. Only the wider slots are covered.
                if slot not in NEAR_SLOTS:
                    covered.add(marker)
            if upcoming:
                for seconds,slot in slots:
                    if slot in NEAR_SLOTS:
                        continue
                    if 0<=(at-now).total_seconds()<=seconds:
                        covered.add(f"reminder_sent:{task['id']}:{at.isoformat()}:{slot}")
            extra = " · "+"、".join(str(step)[:24] for step in task["steps"] if any(x in step for x in ("携带","带上","打印","准备")))[:42] if upcoming else ""
            if extra==" · ":
                extra=""
            text=_digest_entry_text(task, at, field, label, extra, now)
            entries.append({"at":at, "text":text, "covered":covered,
                            "refs":[[task["id"],at.isoformat()]]})
    entries.sort(key=lambda entry: entry["at"])
    return entries, evening


def digest_batches(tasks, now, last, sent=None, refs=None):
    """Return complete-item digest batches; each batch carries its own keys."""
    sent = sent or set()
    entries, evening = _digest_entries(tasks, now, last, sent)
    if not entries:
        return []
    groups = []
    current = []
    used = 0
    for entry in entries:
        size = len(entry["text"])
        if current and used + 1 + size > BALLOON_TEXT_LIMIT:
            groups.append(current)
            current = []
            used = 0
        used += (1 if current else 0) + size
        current.append(entry)
    if current:
        groups.append(current)
    base = "今晚与明早" if evening else "离线及免打扰期间"
    key = "reminder_sent:evening:"+str(now.date())
    batches = []
    for index, group in enumerate(groups, 1):
        title = base + (f"（{index}/{len(groups)}）" if len(groups)>1 else "") + f" · {len(group)} 项"
        covered = set()
        batch_refs = []
        for entry in group:
            covered.update(entry["covered"])
            batch_refs.extend(entry["refs"])
        text = "\n".join(entry["text"] for entry in group)
        batches.append({"title": title[:BALLOON_TITLE_LIMIT], "text": text,
                        "covered": covered, "refs": batch_refs})
    if evening and batches:
        batches[0]["covered"].add(key)
    if refs is not None:
        for batch in batches:
            refs.extend(batch["refs"])
    return batches


def digest(tasks, now, last, sent, refs=None):
    """Compatibility wrapper: the first batch as the old 3-tuple."""
    batches = digest_batches(tasks, now, last, sent)
    if not batches:
        return None
    first = batches[0]
    if refs is not None:
        refs.extend(first["refs"])
    return first["title"], first["text"], first["covered"]


class ReminderWorker(threading.Thread):
    """Daemon thread: polls the local DB (no network) every 30 seconds."""

    def __init__(
        self,
        store: Store,
        *,
        interval: float = 30.0,
        notifier: Callable[[str, str], bool] = windows_notify,
        now_fn: Callable[[], datetime] | None = None,
    ):
        super().__init__(name="notice-reminder-worker", daemon=True)
        self.store = store
        self.interval = interval
        self.notifier = notifier
        self.now_fn = now_fn or (lambda: datetime.now(SHANGHAI))
        self.failures = {}
        self.last_tick = time.monotonic()
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def deliver(self,title,text):
        from .reliability import count
        try:
            ok=bool(self.notifier(title,text))
        except Exception:
            ok=False
        count(self.store,notifications=1,delivered=int(ok))
        return ok

    def tick(self) -> list[dict[str, Any]]:
        self.last_tick = time.monotonic()
        if self.store.get_meta("reminders_enabled", "1") != "1":
            return []
        now = self.now_fn()
        tasks = self.store.list_tasks()
        try:
            from .planner import snapshot as planner_snapshot

            planner_snapshot.attach_prep_bounds(
                self.store, tasks, now=int(now.timestamp() // 60)
            )
        except Exception:
            # A broken optional preparation link must never block reminders.
            pass
        # Paused/ended series, occurrences past an inclusive end date, and
        # preparation past its linked event's cap must not remind.  Annotate
        # the same visibility the dashboard uses; resuming restores them.
        from . import daily_instances
        daily_instances.annotate_series_state(self.store, tasks, now=now)
        active_tasks = [task for task in tasks if not _series_inactive(task)]
        keys = self.store.reminder_sent_keys()
        last = _parse(self.store.get_meta("reminder_tick"))
        if is_quiet_time(now):
            if last is None:
                self.store.set_meta("reminder_tick",now.isoformat())
            return []
        from .journal import push
        batches = digest_batches(active_tasks,now,last,keys)
        hold_tick=False
        if batches:
            attempt=getattr(self,"digest_attempt",0)
            if time.monotonic()<getattr(self,"digest_retry",0):
                hold_tick=attempt<4
            else:
                failed=None
                for batch in batches:
                    title,text,covered,batch_refs=(batch["title"],batch["text"],batch["covered"],batch["refs"])
                    if not self.deliver(title,text):
                        failed=batch
                        break
                    # Only this successfully delivered batch is registered.
                    with self.store._write_scope():
                        push(self.store,title,text,True,batch_refs)
                        self.store.conn.executemany("INSERT OR REPLACE INTO app_meta VALUES (?,?)",[(k,now.isoformat()) for k in covered])
                        self.store.conn.execute("INSERT OR REPLACE INTO app_meta VALUES ('last_digest',?)",(title+"\n"+text,))
                    keys.update(covered)
                if failed is not None:
                    push(self.store,failed["title"],failed["text"],False,failed["refs"])
                    self.digest_attempt=attempt+1
                    self.digest_retry=time.monotonic()+60*(2**attempt)
                    hold_tick=self.digest_attempt<4
                    if not hold_tick:
                        self.digest_retry=time.monotonic()+1800
                        self.digest_attempt=0
                        self.store.set_meta("reminder_digest_failure",now.isoformat())
                    logging.warning("reminder_digest_failed")
                else:
                    self.digest_attempt=0
                    self.digest_retry=0
                    with self.store._write_scope():
                        self.store.conn.execute("DELETE FROM app_meta WHERE key='reminder_digest_failure'")
        if not hold_tick and (not last or abs((now-last).total_seconds())>=60 or batches):
            self.store.set_meta("reminder_tick",now.isoformat())
        pending = due_reminders(active_tasks, now, keys)
        sent: list[dict[str, Any]] = []
        active = {item["key"] for item in pending}
        self.failures = {k:v for k,v in self.failures.items() if k in active}
        for candidate in pending:
            key = candidate["key"]
            count, retry = self.failures.get(key, (0,0))
            if count >= 4 or retry > time.monotonic():
                continue
            if self._halt.is_set() or time.monotonic()-self.last_tick > 45:
                break
            latest = self.store.get_task(candidate["task_id"])
            latest_now = self.now_fn()
            if latest is not None:
                try:
                    planner_snapshot.attach_prep_bounds(
                        self.store, [latest], now=int(latest_now.timestamp() // 60)
                    )
                except Exception:
                    pass
                daily_instances.annotate_series_state(self.store, [latest], now=latest_now)
            latest_active = latest if latest and not _series_inactive(latest) else None
            if (not latest_active or self.store.get_meta("reminders_enabled","1") != "1"
                    or key not in {r["key"] for r in due_reminders([latest_active], latest_now)}):
                continue
            try:
                ok = self.deliver("通知助手 · 事项提醒", candidate["message"])
            except Exception:
                ok = False
            with self.store._write_scope():
                push(self.store,"事项提醒",candidate["message"],ok,[[candidate["task_id"],candidate["at"]]])
                if ok:
                    self.store.conn.execute("INSERT OR REPLACE INTO app_meta VALUES (?,?)",(key,"1"))
            if not ok:
                logging.warning("reminder_failed slot=%s attempt=%d", candidate["slot"], count+1)
                self.failures[key] = count+1, time.monotonic()+60*2**count
                continue
            self.failures.pop(key, None)
            sent.append(candidate)
        return sent

    def run(self) -> None:
        while not self._halt.wait(self.interval):
            try:
                self.tick()
            except Exception:
                logging.error("reminder_tick_failed")
                continue
