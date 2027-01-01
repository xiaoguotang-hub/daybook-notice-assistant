"""Windows deadline reminders: pure candidate selection plus a small worker."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
import time
import os
import subprocess
import sys
import threading
import hashlib
from datetime import datetime, timedelta
from typing import Any, Callable

from .store import SHANGHAI, Store

@dataclass(frozen=True)
class ReminderSchedule:
    deadline_minutes: tuple[int, int] = (1440, 60)
    event_minutes: tuple[int, int] = (120, 30)
    plan_minutes: int = 0
    digest_enabled: bool = True
    digest_time: str = "22:30"
    digest_until: str = "12:00"
    quiet_enabled: bool = True
    quiet_start: str = "23:00"
    quiet_end: str = "08:00"
    offline_minutes: int = 5
    lookback_hours: int = 36

    def quiet(self, clock: str) -> bool:
        if not self.quiet_enabled:
            return False
        if self.quiet_start < self.quiet_end:
            return self.quiet_start <= clock < self.quiet_end
        return clock >= self.quiet_start or clock < self.quiet_end

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or set(raw) != set(asdict(cls())):
            raise ValueError("提醒设置不完整，请刷新后重试")
        values = dict(raw)
        for name in ("quiet_enabled", "digest_enabled"):
            if not isinstance(values[name], bool):
                raise ValueError("提醒开关无效")
        for name in ("digest_time", "digest_until", "quiet_start", "quiet_end"):
            if not isinstance(values[name], str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", values[name]):
                raise ValueError("请选择有效的时刻")
        for name, label in (("deadline_minutes", "待办"), ("event_minutes", "日程")):
            pair = values[name]
            if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                    or any(type(m) is not int or not 1 <= m <= 10080 for m in pair)):
                raise ValueError(label + "的提前时间须在 1 分钟到 7 天之间")
            if pair[0] <= pair[1]:
                raise ValueError(label + "的首次提醒需要早于第二次提醒")
            values[name] = tuple(pair)
        for name, low, high, title in (("plan_minutes", 0, 10080, "计划提前分钟数"),
                                       ("offline_minutes", 1, 60, "离线分钟数"),
                                       ("lookback_hours", 1, 72, "回看小时数")):
            if type(values[name]) is not int or not low <= values[name] <= high:
                raise ValueError(f"{title}须为 {low} 到 {high} 的整数")
        result = cls(**values)
        if result.quiet_enabled and result.quiet_start == result.quiet_end:
            raise ValueError("免打扰的开始和结束时间不能相同")
        if result.digest_enabled and result.quiet(result.digest_time):
            raise ValueError("每日汇总在免打扰时段内，请调整时间或关闭其中一项")
        return result

    def slots(self, kind):
        # Slot IDs identify first/second deliveries. Keep historical sent keys
        # valid even if the user changes the lead time after the first alert.
        if kind == "plan":
            return [(self.plan_minutes * 60, "plan")]
        minutes, keys = ((self.deadline_minutes, ("24h", "1h")) if kind == "deadline"
                         else (self.event_minutes, ("event120", "event30")))
        return [(minutes[1] * 60, keys[1]), (minutes[0] * 60, keys[0])]

    def digest_start(self, now):
        hour, minute = map(int, self.digest_time.split(":"))
        start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if start > now:
            start -= timedelta(days=1)
        return start if self.digest_enabled and now - start < timedelta(minutes=30) else None


DEFAULT_SCHEDULE = ReminderSchedule()


def load_schedule(store):
    raw = store.get_meta("reminder_schedule")
    if raw:
        try:
            return ReminderSchedule.parse(json.loads(raw))
        except (ValueError, TypeError):
            logging.warning("invalid_reminder_schedule")
    return DEFAULT_SCHEDULE


def schedule_state(store):
    rule = load_schedule(store)
    return {
        "schedule": asdict(rule),
        "defaults": asdict(DEFAULT_SCHEDULE),
        "lead_hours": [m / 60 for m in rule.deadline_minutes],
        "event_minutes": list(rule.event_minutes),
        "plan_at_start": rule.plan_minutes == 0,
        "quiet_hours": f"{rule.quiet_start}-{rule.quiet_end}" if rule.quiet_enabled else "",
    }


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


def is_quiet_time(now: datetime, schedule=DEFAULT_SCHEDULE) -> bool:
    return schedule.quiet(now.astimezone(SHANGHAI).strftime("%H:%M"))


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
    tasks: list[dict[str, Any]], now: datetime, sent_keys: set[str] | None = None,
    schedule: ReminderSchedule = DEFAULT_SCHEDULE,
) -> list[dict[str, Any]]:
    """Select distinct reminder slots across deadlines, plans and events."""
    if is_quiet_time(now, schedule):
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
            slots = schedule.slots(kind)
            due = _parse(point)
            if not due:
                continue
            left = (due-now).total_seconds()
            if kind == "plan":
                if left <= 0 and due.date() != now.astimezone(SHANGHAI).date():
                    continue
            elif left <= 0:
                continue
            for seconds, slot in slots:
                if left > seconds:
                    continue
                key = f"reminder_sent:{task['id']}:{due.isoformat()}:{slot}"
                if key not in sent:
                    title = task.get("title") or "事项"
                    lead = f"{seconds // 3600} 小时" if seconds % 3600 == 0 else f"{seconds // 60} 分钟"
                    if kind == "plan":
                        label = description + (f"{lead}内开始" if left > 0 else "时间已到")
                    else:
                        label = lead + "内" + description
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


def _digest_entries(tasks, now, last, sent, schedule):
    now = now.astimezone(SHANGHAI)
    start = schedule.digest_start(now)
    missed = last and now-last >= timedelta(minutes=schedule.offline_minutes)
    if is_quiet_time(now, schedule) or not (start or missed):
        return [], start
    key = "reminder_sent:evening:"+str((start or now).date())
    entries = []
    hour, minute = map(int, schedule.digest_until.split(":"))
    until = ((start or now) + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    for task in tasks:
        if task.get("user_status")!="open" or (task.get("ai_status")=="needs_review" and not task.get("review_confirmed")):
            continue
        if _series_inactive(task):
            continue
        snoozed = _parse(task.get("snoozed_until"))
        if snoozed and snoozed>now:
            continue
        for field, point, label in _points(task):
            slots = schedule.slots(field)
            at=_parse(point)
            if not at:
                continue
            revision=repr((task["id"],field,at.isoformat(),task["title"],task.get("action"),task.get("steps")))
            digest_hash=hashlib.sha256(revision.encode()).hexdigest()[:24]
            slot_key=key+":"+digest_hash
            upcoming=start and slot_key not in sent and now < at <= until
            lost=[]
            if missed:
                for seconds,slot in slots:
                    moment=at-timedelta(seconds=seconds)
                    marker=f"reminder_sent:{task['id']}:{at.isoformat()}:{slot}"
                    if max(last,now-timedelta(hours=schedule.lookback_hours))<moment<=now and marker not in sent and (not snoozed or snoozed<=moment):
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
                # Keep the independent near reminder for an item that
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
    return entries, start


def digest_batches(tasks, now, last, sent=None, refs=None, schedule=DEFAULT_SCHEDULE):
    """Return complete-item digest batches; each batch carries its own keys."""
    sent = sent or set()
    entries, start = _digest_entries(tasks, now, last, sent, schedule)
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
    base = "离线及免打扰期间"
    if start:
        base = "今晚与明早" if schedule.digest_time == "22:30" and schedule.digest_until == "12:00" else "每日汇总"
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
    if start and batches:
        batches[0]["covered"].add("reminder_sent:evening:"+str(start.date()))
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
        schedule = load_schedule(self.store)
        if is_quiet_time(now, schedule):
            if last is None:
                self.store.set_meta("reminder_tick",now.isoformat())
            return []
        from .journal import push
        batches = digest_batches(active_tasks,now,last,keys,schedule=schedule)
        hold_tick=False
        if batches:
            attempt=getattr(self,"digest_attempt",0)
            if time.monotonic()<getattr(self,"digest_retry",0):
                hold_tick=attempt<4
            else:
                failed=None
                for batch in batches:
                    title,text,covered,batch_refs=(batch["title"],batch["text"],batch["covered"],batch["refs"])
                    if self.store.get_meta("reminders_enabled", "1") != "1" or load_schedule(self.store) != schedule:
                        return []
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
        pending = due_reminders(active_tasks, now, keys, schedule)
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
                    or key not in {r["key"] for r in due_reminders([latest_active], latest_now, schedule=load_schedule(self.store))}):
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
