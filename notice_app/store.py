"""SQLite state for the local notice dashboard and background sync worker."""
from __future__ import annotations

from contextlib import contextmanager
import dataclasses
import hashlib
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable

from notice_parser.models import NormalizedMessage, TaskOut
from notice_parser.tasks import normalize_for_match

from . import briefing, notice_changes
from .recurrence import (
    RecurrenceEnded,
    advance_timepoint,
    event_occurrence_cap,
    next_occurrence,
    normalize_recurrence,
    resolved_until_date,
    within_event_cap,
)
from .paths import PROJECT_ROOT


SHANGHAI = timezone(timedelta(hours=8), name="Asia/Shanghai")
SCHEMA_VERSION = 2


def now_iso() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def _parse_store_time(value: Any) -> datetime | None:
    """Parse an aware ISO time stored on a task; naive/garbage values are ignored."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(SHANGHAI)


def current_plan_period(
    task: dict[str, Any], now: datetime
) -> tuple[str | None, dict[str, Any] | None]:
    """Return the plan period that is currently "next" for a task.

    The page reads ``plan.at``/``plan.minutes``.  Three storage shapes exist:
    scheduled preparation (``plan.study.parts``), adopted multi-segment plans
    (``plan.segments``) and a simple minute plan (``plan.at``).  They all use
    the nearest period that has not ended yet.  A segment already marked with
    a ``result`` is completed and skipped; if every pending segment is over,
    the last pending one is kept as the historical display fallback.
    """
    plan = task.get("plan") or {}
    study = plan.get("study") or {}
    if study.get("scheduled"):
        for part in study.get("parts") or []:
            at = _parse_store_time(part.get("at"))
            if at is not None and at + timedelta(minutes=part.get("minutes") or 0) > now:
                return "study", part
        return "study", None
    if plan.get("segments"):
        pending = [part for part in plan["segments"] if not part.get("result")]
        for part in pending:
            at = _parse_store_time(part.get("at"))
            if at is not None and at + timedelta(minutes=part.get("minutes") or 0) > now:
                return "segments", part
        return "segments", pending[-1] if pending else None
    if _parse_store_time(plan.get("at")) is not None:
        return "plan", plan
    return None, None


def next_snooze_period(task: dict[str, Any], now: datetime) -> datetime | None:
    """Start of the nearest pending period that has not started yet.

    A period that is already in progress (or over) never blocks snoozing, so a
    short snooze during the current period still works.  The cap protects the
    next period the user has not reached yet; snooze must not jump over it.
    """
    plan = task.get("plan") or {}
    study = plan.get("study") or {}
    if study.get("scheduled"):
        candidates = list(study.get("parts") or [])
    elif plan.get("segments"):
        candidates = [part for part in plan["segments"] if not part.get("result")]
    else:
        at = _parse_store_time(plan.get("at"))
        return at if at is not None and at > now else None
    starts = []
    for part in candidates:
        at = _parse_store_time(part.get("at"))
        if at is not None and at > now:
            starts.append(at)
    return min(starts) if starts else None


def snooze_limit(task: dict[str, Any], now: datetime) -> datetime | None:
    """Latest moment snooze may resume for this task.

    Keeps the existing official-time protection (deadline/event start minus one
    hour, so the 1h/30min reminder slots are never swallowed) and adds the
    nearest unfinished plan period that has not started yet.
    """
    limits: list[datetime] = []
    for key in ("deadline", "event_start"):
        at = _parse_store_time((task.get(key) or {}).get("at"))
        if at is not None:
            limits.append(at - timedelta(hours=1))
    period = next_snooze_period(task, now)
    if period is not None:
        limits.append(period)
    return min(limits) if limits else None


def clamp_snooze_until(task: dict[str, Any], requested: datetime, now: datetime) -> datetime:
    """Clamp a requested snooze end to the shared protective limit."""
    limit = snooze_limit(task, now)
    return min(requested, limit) if limit is not None else requested
class EditUndoConflict(ValueError):
    """The recorded edit can no longer be reverted without overwriting newer work."""


def default_db_path() -> Path:
    override = os.environ.get("NOTICE_ASSISTANT_DB")
    if override:
        return Path(override).expanduser()
    return PROJECT_ROOT / "data" / "notice_assistant.sqlite3"


SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    account_id TEXT NOT NULL,
    conversation_type TEXT NOT NULL DEFAULT 'group',
    conversation_id TEXT NOT NULL,
    conversation_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (source, account_id, conversation_type, conversation_id)
);

CREATE TABLE IF NOT EXISTS source_state (
    source_id INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    last_until REAL,
    last_attempt_at TEXT,
    last_success_at TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    error_code TEXT,
    error_message TEXT,
    last_new_messages INTEGER NOT NULL DEFAULT 0,
    last_analyzed_messages INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    ts REAL NOT NULL,
    ts_iso TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    is_self INTEGER,
    content TEXT NOT NULL,
    source_offset TEXT,
    analysis_status TEXT NOT NULL DEFAULT 'pending',
    ingested_at TEXT NOT NULL,
    processed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_pending
    ON messages(source_id, analysis_status, ts);
CREATE INDEX IF NOT EXISTS idx_messages_source_ts
    ON messages(source_id, ts);

CREATE TABLE IF NOT EXISTS unresolved_media (
    id TEXT PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    ts_iso TEXT NOT NULL,
    conversation_name TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    reason TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_unresolved_ts ON unresolved_media(ts_iso);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    ai_status TEXT NOT NULL,
    ai_category TEXT NOT NULL,
    title TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT '',
    steps_json TEXT NOT NULL DEFAULT '[]',
    deadline_json TEXT,
    event_start_json TEXT,
    deadline_at TEXT,
    event_at TEXT,
    relevance_reason TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    review_flags_json TEXT NOT NULL DEFAULT '[]',
    uncertainties_json TEXT NOT NULL DEFAULT '[]',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    recurrence_json TEXT,
    user_status TEXT NOT NULL DEFAULT 'open',
    snoozed_until TEXT,
    review_confirmed INTEGER NOT NULL DEFAULT 0,
    confirmed_at TEXT,
    completed_at TEXT,
    dismissed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_user_status ON tasks(user_status);

-- A cleared occurrence remains done for deduplication, study credits and
-- recurring series.  Do not skip it or generate another occurrence.
CREATE TABLE IF NOT EXISTS cleared_tasks (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    cleared_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_events_task ON task_events(task_id, id);

CREATE TABLE IF NOT EXISTS ai_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    source_id INTEGER,
    batches INTEGER NOT NULL DEFAULT 0,
    batches_succeeded INTEGER NOT NULL DEFAULT 0,
    batches_cached INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    prompt_cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ai_usage_at ON ai_usage(at);

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _json_or(value: str | None, default: Any) -> Any:
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def _time_key(point: dict[str, Any] | None) -> str:
    if not isinstance(point, dict):
        return ""
    at = point.get("at")
    if at:
        # Timestamps produced by the parser use one canonical ISO representation.
        return str(at)
    return normalize_for_match(str(point.get("raw") or ""))


def _recurrence_day(task: dict[str, Any], fallback: Any) -> Any:
    """Best local date for a task's occurrence (used to resolve bare month/day)."""
    rule = task.get("recurrence") or {}
    anchor = rule.get("anchor_date") if isinstance(rule, dict) else None
    if isinstance(anchor, str):
        try:
            return datetime.fromisoformat(anchor).date()
        except ValueError:
            pass
    for key in ("deadline", "event_start"):
        point = task.get(key)
        if not isinstance(point, dict) or not point.get("at"):
            continue
        try:
            parsed = datetime.fromisoformat(str(point["at"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        return parsed.date()
    return fallback


def _evidence_key(evidence: dict[str, Any]) -> tuple[str, str]:
    return str(evidence.get("message_id") or ""), normalize_for_match(
        str(evidence.get("quote") or "")
    )


def _merge_evidence(
    incoming: Iterable[dict[str, Any]], existing: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    merged: list[dict[str, Any]] = []
    for item in [*incoming, *existing]:
        key = _evidence_key(item)
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def _task_dict(task: TaskOut | dict[str, Any]) -> dict[str, Any]:
    if isinstance(task, TaskOut):
        return dataclasses.asdict(task)
    if dataclasses.is_dataclass(task):
        return dataclasses.asdict(task)
    return dict(task)


def _conversation_keys(task: dict[str, Any]) -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    for evidence in task.get("evidence") or []:
        if not isinstance(evidence, dict):
            continue
        platform = str(evidence.get("platform") or "")
        conversation_id = str(evidence.get("conversation_id") or "")
        if platform or conversation_id:
            result.add((platform, conversation_id))
    return result


def _match_score(incoming: dict[str, Any], existing: dict[str, Any]) -> float:
    """Conservative same-task matching across repeated/updated analyses.

    Evidence message ids are the strongest signal. If a later correction has a
    changed deadline and therefore a different incoming id, title similarity in
    the same conversation can still update the original task.
    """

    if any({"local_risk","supplement"} & set(t.get("review_flags") or []) for t in (incoming,existing)):
        return 1000.0 if incoming["id"] == existing["id"] else 0.0
    left, right = _conversation_keys(incoming), _conversation_keys(existing)
    if left and right and left.isdisjoint(right):
        return 0.0
    if incoming.get("id") == existing.get("id"):
        return 1000.0
    title_a = normalize_for_match(str(incoming.get("title") or ""))
    title_b = normalize_for_match(str(existing.get("title") or ""))
    if not title_a or not title_b:
        return 0.0
    same_title = title_a == title_b
    ratio = SequenceMatcher(None, title_a, title_b, autojunk=False).ratio()
    if not same_title and ratio < 0.84:
        return 0.0
    incoming_evidence = {
        str(e.get("message_id"))
        for e in incoming.get("evidence") or []
        if isinstance(e, dict)
    }
    existing_evidence = {
        str(e.get("message_id"))
        for e in existing.get("evidence") or []
        if isinstance(e, dict)
    }
    shared = bool(incoming_evidence & existing_evidence)
    same_times = _time_key(incoming.get("deadline")) == _time_key(
        existing.get("deadline")
    ) and _time_key(incoming.get("event_start")) == _time_key(existing.get("event_start"))
    same_conversation = bool(
        _conversation_keys(incoming) & _conversation_keys(existing)
    )
    if same_times:
        if shared:
            return 900.0 if same_title else 700.0 + ratio * 100.0
        if same_conversation:
            return 800.0 if same_title else 600.0 + ratio * 100.0
        return 0.0
    # A recurring assignment can have the exact same title every week.
    # Require an explicit change in new, verified evidence before moving it.
    if same_conversation and any(
        e.get("verified") and e.get("message_id") not in existing_evidence
        and re.search(r"更正|改为|改到|改至|提前至|延期|延至|延长至|推迟|调整为|改期|顺延", e.get("quote", ""))
        for e in incoming.get("evidence", [])
    ):
        return 760.0 if shared else 650.0
    if shared and (existing.get("deadline") or {}).get("manual"):
        return 850.0
    return 0.0


class _MatchIndex:
    """Candidate buckets for the expensive fuzzy ``_match_score``.

    Every positive score needs either the same id, a shared conversation, a
    shared message id, or the identical normalized title.  Bucketing those
    fast keys avoids an O(N²) scan when many new tasks are imported.  The
    buckets contain ids and candidates are returned in the original task
    order, so equal-score tie breaking stays unchanged.
    """

    def __init__(self, tasks: list[dict[str, Any]]):
        self.by_id: dict[Any, dict[str, Any]] = {}
        self.order: dict[Any, int] = {}
        self.by_title: dict[str, set[Any]] = {}
        self.by_conversation: dict[tuple[str, str], set[Any]] = {}
        self.by_evidence: dict[str, set[Any]] = {}
        self._keys: dict[Any, tuple[str, set[tuple[str, str]], set[str]]] = {}
        for task in tasks:
            self.add(task)

    @staticmethod
    def _keys_for(task: dict[str, Any]) -> tuple[str, set[tuple[str, str]], set[str]]:
        title = normalize_for_match(str(task.get("title") or ""))
        conversation = _conversation_keys(task)
        evidence = {
            str(e.get("message_id"))
            for e in task.get("evidence") or []
            if isinstance(e, dict)
        }
        return title, conversation, evidence

    def _bind(self, key: Any, task: dict[str, Any]) -> None:
        title, conversation, evidence = self._keys_for(task)
        self._keys[key] = (title, conversation, evidence)
        self.by_id[key] = task
        if title:
            self.by_title.setdefault(title, set()).add(key)
        for item in conversation:
            self.by_conversation.setdefault(item, set()).add(key)
        for item in evidence:
            self.by_evidence.setdefault(item, set()).add(key)

    def add(self, task: dict[str, Any]) -> None:
        key = task["id"]
        self.order[key] = len(self.order)
        self._bind(key, task)

    def refresh(self, task: dict[str, Any]) -> None:
        key = task["id"]
        title, conversation, evidence = self._keys[key]
        if title:
            self.by_title[title].discard(key)
        for item in conversation:
            self.by_conversation[item].discard(key)
        for item in evidence:
            self.by_evidence[item].discard(key)
        self._bind(key, task)

    def candidates(self, task: dict[str, Any]) -> list[dict[str, Any]]:
        key = task.get("id")
        found: set[Any] = set()
        if key in self.by_id:
            found.add(key)
        # Special review rows can only match exactly by id.
        if any({"local_risk", "supplement"} & set(t.get("review_flags") or [])
               for t in (task,)):
            return [self.by_id[k] for k in sorted(found, key=self.order.__getitem__)]
        title = normalize_for_match(str(task.get("title") or ""))
        if not title:
            return [self.by_id[k] for k in sorted(found, key=self.order.__getitem__)]
        found.update(self.by_title.get(title, ()))
        for conversation in _conversation_keys(task):
            found.update(self.by_conversation.get(conversation, ()))
        for evidence in task.get("evidence") or []:
            if isinstance(evidence, dict):
                found.update(self.by_evidence.get(str(evidence.get("message_id")), ()))
        return [self.by_id[k] for k in sorted(found, key=self.order.__getitem__)]


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._lock_file: Any = None
        self._acquire_instance_lock()
        self.conn = sqlite3.connect(str(self.path), timeout=20, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        try:
            with self._lock:
                if self.conn.execute("PRAGMA quick_check").fetchone()[0]!="ok":
                    raise sqlite3.DatabaseError("数据库完整性异常")
                self.conn.execute("PRAGMA foreign_keys = ON")
                self.conn.execute("PRAGMA journal_mode = WAL")
                self.conn.execute("PRAGMA synchronous = FULL")
                self.conn.execute("PRAGMA busy_timeout = 20000")
                pre_existing = self.conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'"
                ).fetchone()
                before = set()
                if pre_existing is not None:
                    before = {
                        row["name"] for row in self.conn.execute("PRAGMA table_info(tasks)")
                    }
                    if "recurrence_json" not in before:
                        from .backup import create_backup
                        create_backup(self.path)
                self.conn.executescript(SCHEMA)
                columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(tasks)")}
                if "recurrence_json" not in columns:
                    self.conn.execute("ALTER TABLE tasks ADD COLUMN recurrence_json TEXT")
                self.conn.execute(
                    """INSERT INTO app_meta(key, value) VALUES ('schema_version', ?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value
                       WHERE CAST(app_meta.value AS INTEGER) < CAST(excluded.value AS INTEGER)""",
                    (str(SCHEMA_VERSION),),
                )
                self.conn.commit()
                from .integrity import inspect
                with self.conn:
                    inspect(self.conn,repair=True)
                briefing.recover(self)
        except Exception:
            try:
                self.conn.close()
            finally:
                self._release_instance_lock()
            raise

    def quarantine_keys(self,keys):
        from uuid import uuid4
        for key in keys:
            self.conn.execute("UPDATE app_meta SET key=? WHERE key=?",("archived:"+uuid4().hex+":"+key,key))

    def _acquire_instance_lock(self) -> None:
        lock_path = Path(str(self.path) + ".lock")
        handle = open(lock_path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise RuntimeError(
                "数据库正在被另一个通知助手进程使用（后台或 sync-once）。"
                "请先关闭另一个进程，避免同时写入。"
            ) from exc
        self._lock_file = handle

    def _release_instance_lock(self) -> None:
        handle = self._lock_file
        if handle is None:
            return
        self._lock_file = None
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()

    def close(self) -> None:
        with self._lock:
            self.conn.close()
            self._release_instance_lock()

    def restore_from_backup(self, source_path: str | Path | sqlite3.Connection) -> None:
        """Atomically replace live state with a validated current-schema backup."""

        borrowed = isinstance(source_path, sqlite3.Connection)
        src = source_path if borrowed else sqlite3.connect(Path(source_path).resolve().as_uri()+"?mode=ro", uri=True, timeout=20)
        try:
            check = src.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise ValueError("备份文件完整性校验失败")
            columns = {row[1] for row in src.execute("PRAGMA table_info(tasks)")}
            if "recurrence_json" not in columns:
                raise ValueError("这个备份来自旧版本，不能直接恢复")
            with self._lock:
                self.conn.commit()
                from .backup import validate
                validate(src)
                login = self.get_meta("qq_last_logon")
                from contextlib import closing
                with closing(sqlite3.connect(":memory:")) as staged:
                    src.backup(staged)
                    if login:
                        staged.execute("INSERT OR REPLACE INTO app_meta VALUES ('qq_last_logon',?)",(login,))
                    staged.execute("DELETE FROM app_meta WHERE key='bulk_undo'")
                    staged.commit()
                    staged.backup(self.conn)
                self.conn.commit()
                self.conn.execute("PRAGMA foreign_keys = ON")
                briefing.recover(self)
        finally:
            if not borrowed:
                src.close()

    # ── sources & cursors ──────────────────────────────────────────────────

    def add_source(
        self,
        *,
        source: str,
        account_id: str,
        conversation_id: str,
        conversation_name: str,
        conversation_type: str = "group",
        enabled: bool = True,
    ) -> int:
        if source not in {"wechat", "qq"}:
            raise ValueError("source must be wechat or qq")
        if conversation_type not in {"group", "direct"}:
            raise ValueError("conversation_type must be group or direct")
        now = now_iso()
        with self._lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO sources (
                    source, account_id, conversation_type, conversation_id,
                    conversation_name, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, account_id, conversation_type, conversation_id)
                DO UPDATE SET conversation_name = excluded.conversation_name,
                              enabled = excluded.enabled
                """,
                (
                    source,
                    account_id,
                    conversation_type,
                    conversation_id,
                    conversation_name,
                    1 if enabled else 0,
                    now,
                ),
            )
            row = self.conn.execute(
                """
                SELECT id FROM sources
                WHERE source=? AND account_id=? AND conversation_type=? AND conversation_id=?
                """,
                (source, account_id, conversation_type, conversation_id),
            ).fetchone()
            source_id = int(row["id"])
            self.conn.execute("DELETE FROM app_meta WHERE key=?", (f"removed_group:{source_id}",))
            self.conn.execute(
                "INSERT OR IGNORE INTO source_state(source_id) VALUES (?)", (source_id,)
            )
            return source_id

    def enable_wechat_groups(self, rows: list[tuple[str, str, str]]) -> None:
        with self._lock, self.conn:
            for account, room, label in rows:
                source_id = self.conn.execute(
                    """INSERT INTO sources (source, account_id, conversation_type, conversation_id,
                                            conversation_name, enabled, created_at)
                       VALUES ('wechat', ?, 'group', ?, ?, 1, ?)
                       ON CONFLICT(source, account_id, conversation_type, conversation_id)
                       DO UPDATE SET enabled=1, conversation_name=excluded.conversation_name
                       RETURNING id""", (account, room, label, now_iso())
                ).fetchone()[0]
                self.conn.execute("INSERT OR IGNORE INTO source_state(source_id) VALUES (?)", (source_id,))

    def rename_visual_source(
        self, source_id: int, account_id: str, conversation_id: str, conversation_name: str
    ) -> bool:
        """Correct a visual source's WeChat name and reset its OCR anchor.

        Existing messages/tasks are kept for history, but a renamed group
        starts as "new" and is not read until the next explicit/logon pass.
        """

        with self._lock, self.conn:
            source = self.conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            if source is None or source["source"] != "wechat":
                return False
            other = self.conn.execute(
                """SELECT id FROM sources WHERE source='wechat' AND account_id=?
                   AND conversation_type=? AND conversation_id=? AND id<>?""",
                (account_id, source["conversation_type"], conversation_id, source_id),
            ).fetchone()
            if other is not None:
                return False
            self.conn.execute(
                """UPDATE sources SET account_id=?, conversation_id=?, conversation_name=?
                   WHERE id=?""",
                (account_id, conversation_id, conversation_name, source_id),
            )
            self.conn.execute(
                """UPDATE source_state SET last_until=NULL, last_attempt_at=NULL,
                   last_success_at=NULL, status='new', error_code=NULL, error_message=NULL,
                   last_new_messages=0, last_analyzed_messages=0 WHERE source_id=?""",
                (source_id,),
            )
            self.quarantine_keys([f"analysis:{source_id}", f"capture:{source_id}",
                                  f"visual_anchor_context:{source_id}",
                                  f"visual_read_checkpoint:{source_id}"])
            self.conn.execute("DELETE FROM app_meta WHERE key=?", (f"visual_anchor:{source_id}",))
            self.conn.execute("DELETE FROM app_meta WHERE key=?", (f"visual_coverage:{source_id}",))
            self.conn.execute("DELETE FROM app_meta WHERE key=?", (f"initial_since:{source_id}",))
            return True

    def list_sources(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM sources WHERE NOT EXISTS (SELECT 1 FROM app_meta WHERE key='removed_group:' || sources.id) ORDER BY id").fetchall()
            states = {
                int(row["source_id"]): dict(row)
                for row in self.conn.execute("SELECT * FROM source_state").fetchall()
            }
        result = []
        for row in rows:
            source = dict(row)
            if enabled_only and not source["enabled"]:
                continue
            state = states.get(int(row["id"]), {})
            state.pop("source_id", None)
            source["state"] = state
            result.append(source)
        return result

    def get_source(self, source_id: int) -> dict[str, Any] | None:
        for source in self.list_sources():
            if int(source["id"]) == int(source_id):
                return source
        return None

    def set_source_enabled(self, source_id: int, enabled: bool) -> bool:
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE sources SET enabled=? WHERE id=?", (1 if enabled else 0, source_id)
            )
            return cur.rowcount > 0

    def archive_group(self, source_id: int) -> None:
        # Preserve source IDs, evidence, and progress when re-adding a group.
        with self._write_scope():
            self.conn.execute("UPDATE sources SET enabled=0 WHERE id=?", (source_id,))
            self.conn.execute("INSERT OR REPLACE INTO app_meta VALUES (?,?)",
                              (f"removed_group:{source_id}", now_iso()))

    def remove_source(self, source_id: int) -> bool:
        with self._lock, self.conn:
            cur = self.conn.execute("DELETE FROM sources WHERE id=?", (source_id,))
            return cur.rowcount > 0

    def claim_qq_logon(self, logon_id: str) -> bool:
        """Reserve the one automatic attempt before reading, even if it later fails."""
        with self._lock, self.conn:
            changed = self.conn.execute(
                """INSERT INTO app_meta(key, value) VALUES ('qq_last_logon', ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value
                   WHERE app_meta.value <> excluded.value""",
                (logon_id,),
            )
            return changed.rowcount == 1

    def initial_since(self, source_id: int, proposed: int) -> int:
        key = f"initial_since:{source_id}"
        with self._lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO app_meta(key, value) VALUES (?, ?)",
                              (key, str(proposed)))
            return int(self.get_meta(key))

    def record_source_error(
        self, source_id: int, code: str, message: str, *, at: str | None = None
    ) -> None:
        stamp = at or now_iso()
        with self._lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO source_state(source_id, last_attempt_at, status, error_code, error_message)
                VALUES (?, ?, 'error', ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    last_attempt_at = excluded.last_attempt_at,
                    status = 'error',
                    error_code = excluded.error_code,
                    error_message = excluded.error_message
                """,
                (source_id, stamp, code, message[:500]),
            )

    # ── messages & pending work ────────────────────────────────────────────

    def ingest_messages(
        self, source_id: int, messages: Iterable[NormalizedMessage], *, at: str | None = None
    ) -> int:
        stamp = at or now_iso()
        added = 0
        with self._lock, self.conn:
            for message in messages:
                cur = self.conn.execute(
                    """
                    INSERT OR IGNORE INTO messages (
                        id, source_id, ts, ts_iso, sender_name, is_self, content,
                        source_offset, analysis_status, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        message.id,
                        source_id,
                        message.ts,
                        message.ts_iso,
                        message.sender_name,
                        None if message.is_self is None else (1 if message.is_self else 0),
                        message.content,
                        message.source_offset,
                        stamp,
                    ),
                )
                if cur.rowcount and cur.rowcount > 0:
                    added += int(cur.rowcount)
        return added

    @staticmethod
    def _message_from_row(row: sqlite3.Row, source: dict[str, Any]) -> NormalizedMessage:
        is_self_raw = row["is_self"]
        return NormalizedMessage(
            id=str(row["id"]),
            source=str(source["source"]),
            account_id=str(source["account_id"]),
            conversation_id=str(source["conversation_id"]),
            conversation_type=str(source["conversation_type"]),  # type: ignore[arg-type]
            conversation_name=str(source["conversation_name"]),
            sender_name=str(row["sender_name"]),
            is_self=None if is_self_raw is None else bool(is_self_raw),
            ts=float(row["ts"]),
            ts_iso=str(row["ts_iso"]),
            content=str(row["content"]),
            source_offset=row["source_offset"],
        )

    def get_pending_messages(self, source_id: int) -> list[NormalizedMessage]:
        source = self.get_source(source_id)
        if source is None:
            return []
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT * FROM messages
                WHERE source_id = ? AND analysis_status = 'pending'
                ORDER BY ts, rowid
                """,
                (source_id,),
            ).fetchall()
        return [self._message_from_row(row, source) for row in rows]

    def get_context_messages(
        self,
        source_id: int,
        before_ts: float,
        *,
        limit: int = 20,
        max_age_seconds: float = 6 * 3600,
    ) -> list[NormalizedMessage]:
        source = self.get_source(source_id)
        if source is None:
            return []
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT * FROM messages
                WHERE source_id = ? AND analysis_status = 'processed'
                  AND ts < ? AND ts >= ?
                ORDER BY ts DESC, rowid DESC
                LIMIT ?
                """,
                (source_id, before_ts, before_ts - max_age_seconds, limit),
            ).fetchall()
        return [self._message_from_row(row, source) for row in reversed(rows)]

    def mark_messages_processed(self, ids: Iterable[str], *, at: str | None = None) -> int:
        stamp = at or now_iso()
        ids = list(ids)
        if not ids:
            return 0
        with self._lock, self.conn:
            cur = self.conn.executemany(
                "UPDATE messages SET analysis_status='processed', processed_at=? WHERE id=? AND analysis_status='pending'",
                [(stamp, message_id) for message_id in ids],
            )
            return cur.rowcount

    def cleanup_messages(self, *, keep_days: int = 30, now: datetime | None = None) -> int:
        cutoff = ((now or datetime.now(SHANGHAI)) - timedelta(days=keep_days)).isoformat(
            timespec="seconds"
        )
        with self._lock, self.conn:
            cur = self.conn.execute(
                """DELETE FROM messages WHERE analysis_status='processed' AND processed_at < ?
                   AND id NOT IN (SELECT json_extract(j.value,'$.message_id') FROM tasks t,
                       json_each(t.evidence_json) j WHERE json_extract(j.value,'$.message_id') IS NOT NULL)
                   AND id NOT IN (SELECT json_extract(detail_json,'$.source.message_id') FROM task_events
                       WHERE json_extract(detail_json,'$.source.message_id') IS NOT NULL)""",
                (cutoff,),
            )
            self.conn.execute("DELETE FROM app_meta WHERE key GLOB 'outcome:*' AND NOT EXISTS (SELECT 1 FROM messages WHERE id=substr(app_meta.key,9))")
            return cur.rowcount

    # ── media placeholders that the parser cannot read ────────────────────

    def ingest_unresolved(
        self, source_id: int, records: Iterable[Any], *, at: str | None = None
    ) -> int:
        stamp = at or now_iso()
        added = 0
        with self._lock, self.conn:
            for record in records:
                cur = self.conn.execute(
                    """
                    INSERT OR IGNORE INTO unresolved_media (
                        id, source_id, ts_iso, conversation_name, sender_name, reason, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(record.message_id),
                        source_id,
                        str(record.timestamp),
                        str(record.conversation_name),
                        str(record.sender_name),
                        str(record.reason),
                        stamp,
                    ),
                )
                if cur.rowcount and cur.rowcount > 0:
                    added += int(cur.rowcount)
        return added

    def recent_unresolved(self, *, days: int = 7, now: datetime | None = None) -> dict[str, Any]:
        reference = now or datetime.now(SHANGHAI)
        cutoff = (reference - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n, MAX(ts_iso) AS latest FROM unresolved_media WHERE ts_iso >= ?",
                (cutoff,),
            ).fetchone()
            groups = self.conn.execute(
                """SELECT s.source AS platform, s.conversation_name, COUNT(*) AS count,
                          MAX(m.ts_iso) AS latest_at
                   FROM unresolved_media m JOIN sources s ON s.id=m.source_id
                   WHERE m.ts_iso >= ? GROUP BY m.source_id ORDER BY latest_at DESC""",
                (cutoff,),
            ).fetchall()
        return {"recent_7d": int(row["n"] or 0), "latest_at": row["latest"],
                "groups": [dict(group) for group in groups]}

    # ── tasks ──────────────────────────────────────────────────────────────

    def save_plan(self, tid, plan, *, expected=None):
        with self._lock, self.conn:
            old = self.get_task(tid)
            if not old or old["user_status"] != "open":
                raise ValueError("事项已结束")
            if expected is not None and any(old.get(k) != expected.get(k) for k in ("plan","deadline","event_start")):
                raise ValueError("时间已更新，请重新打开计划")
            if old["plan"] == plan:
                return old
            stamp = now_iso()
            self.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
                              ("plan:" + tid, json.dumps(plan)))
            self.conn.execute("""UPDATE tasks SET updated_at=?, snoozed_until=CASE WHEN snoozed_until>?
                               THEN NULL ELSE snoozed_until END WHERE id=?""", (stamp, plan.get("at"), tid))
            self._record_task_event_tx(tid, "user_plan", stamp, {"before":old["plan"],"plan":plan})
            return self.get_task(tid)

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                """SELECT t.*, c.cleared_at FROM tasks t LEFT JOIN cleared_tasks c ON c.task_id=t.id
                   ORDER BY t.updated_at DESC, t.id"""
            ).fetchall()
            plans = {k[5:]:_json_or(v,{}) for k,v in self.conn.execute("SELECT key,value FROM app_meta WHERE key GLOB 'plan:*'")}
            return [self._row_to_task(row,plans) for row in rows]

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                """SELECT t.*, c.cleared_at FROM tasks t LEFT JOIN cleared_tasks c ON c.task_id=t.id
                   WHERE t.id=?""", (task_id,)
            ).fetchone()
        return self._row_to_task(row) if row else None

    def _row_to_task(self, row: sqlite3.Row, plans=None) -> dict[str, Any]:
        data = dict(row)
        return {
            "id": data["id"],
            "plan": plans.get(data["id"],{}) if plans is not None else _json_or(self.get_meta("plan:" + data["id"]), {}),
            "created_at": data["created_at"],
            "updated_at": data["updated_at"],
            "last_seen_at": data["last_seen_at"],
            "ai_status": data["ai_status"],
            "ai_category": data["ai_category"],
            "title": data["title"],
            "action": data["action"],
            "steps": _json_or(data["steps_json"], []),
            "deadline": _json_or(data["deadline_json"], None),
            "event_start": _json_or(data["event_start_json"], None),
            "relevance_reason": data["relevance_reason"],
            "confidence": data["confidence"],
            "review_flags": _json_or(data["review_flags_json"], []),
            "uncertainties": _json_or(data["uncertainties_json"], []),
            "evidence": _json_or(data["evidence_json"], []),
            "recurrence": _json_or(data["recurrence_json"], None),
            "user_status": data["user_status"],
            "snoozed_until": data["snoozed_until"],
            "review_confirmed": bool(data["review_confirmed"]),
            "confirmed_at": data["confirmed_at"],
            "completed_at": data["completed_at"],
            "dismissed_at": data["dismissed_at"],
            "cleared_at": data.get("cleared_at"),
        }

    def _record_task_event_tx(
        self, task_id: str, kind: str, at: str, detail: dict[str, Any] | None = None
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO task_events(task_id, at, kind, detail_json) VALUES (?, ?, ?, ?)",
            (task_id, at, kind, json.dumps(detail or {}, ensure_ascii=False)),
        )
        return int(cur.lastrowid)

    def _upsert_tasks_tx(
        self, tasks: Iterable[TaskOut | dict[str, Any]], at: str, pending_ids=None, *, category=""
    ) -> tuple[int, int]:
        created = 0
        updated = 0
        rows = self.conn.execute("SELECT * FROM tasks").fetchall()
        existing: list[dict[str, Any]] = [self._row_to_task(row,{}) for row in rows]
        match_index = _MatchIndex(existing)
        for raw_task in tasks:
            task = _task_dict(raw_task)
            if pending_ids is not None and notice_changes.intercept(self, existing, task, at, pending_ids):
                updated += 1
                continue
            best: dict[str, Any] | None = None
            best_score = 0.0
            for candidate in match_index.candidates(task):
                score = _match_score(task, candidate)
                if score > best_score:
                    best, best_score = candidate, score
            evidence_in = [
                e for e in task.get("evidence") or [] if isinstance(e, dict)
            ]
            deadline = task.get("deadline")
            event_start = task.get("event_start")
            if best and best.get("user_status")=="done" and pending_ids:
                from .quality import EXTRA,completed_match
                if any(e.get("verified") and e["message_id"] in pending_ids and EXTRA.search(e["quote"])
                       and completed_match(best,e) for e in evidence_in):
                    # A follow-up must not rewrite the historical task.
                    continue
            if best is not None:
                old_deadline = best.get("deadline") or {}
                seen = {e["message_id"] for e in best["evidence"] if e.get("verified")}
                incoming = {e["message_id"] for e in evidence_in if e.get("verified")}
                # An old extraction has the original task id even after a correction.
                # Replayed context must not roll back the current deadline or review.
                if seen and incoming and incoming <= seen:
                    self.conn.execute("UPDATE tasks SET last_seen_at=? WHERE id=?", (at, best["id"]))
                    updated += 1
                    continue
                if pending_ids is not None:
                    # An unrelated re-extraction must not erase a confirmed
                    # edit, a manually set event, or the other official time.
                    if best.get("review_confirmed") or not incoming or not deadline or old_deadline.get("manual"):
                        deadline = best.get("deadline")
                    if best.get("review_confirmed") or not incoming or not event_start or (best.get("event_start") or {}).get("manual"):
                        event_start = best.get("event_start")
                    if best.get("review_confirmed"):
                        for field in ("action", "title", "steps"):
                            task[field] = best[field]
                elif old_deadline.get("manual"):
                    deadline = old_deadline
            deadline_at = deadline.get("at") if isinstance(deadline, dict) else None
            event_at = event_start.get("at") if isinstance(event_start, dict) else None
            recurrence = normalize_recurrence(task.get("recurrence"))
            if recurrence is None and best is not None:
                # Group-sync re-analysis does not carry manual recurrence;
                # never erase a rule the user set on the same task.
                recurrence = best.get("recurrence")
            common = (
                task.get("title") or "",
                task.get("action") or "",
                json.dumps(task.get("steps") or [], ensure_ascii=False),
                json.dumps(deadline, ensure_ascii=False) if deadline is not None else None,
                json.dumps(event_start, ensure_ascii=False) if event_start is not None else None,
                deadline_at,
                event_at,
                task.get("relevance_reason") or "",
                float(task.get("confidence") or 0.0),
                json.dumps(task.get("review_flags") or [], ensure_ascii=False),
                json.dumps(task.get("uncertainties") or [], ensure_ascii=False),
                json.dumps(recurrence, ensure_ascii=False) if recurrence else None,
            )
            ai_status = str(task.get("status") or task.get("ai_status") or "needs_review")
            ai_category = str(task.get("ai_category") or "maybe")
            if best is not None and best_score >= 500:
                existing_evidence = [
                    e for e in best.get("evidence") or [] if isinstance(e, dict)
                ]
                merged_evidence = _merge_evidence(evidence_in, existing_evidence)
                changes: dict[str, Any] = {}
                if best.get("ai_status") != ai_status:
                    changes["ai_status"] = [best.get("ai_status"), ai_status]
                if best.get("deadline") != deadline:
                    changes["deadline"] = [best.get("deadline"), deadline]
                if best.get("event_start") != event_start:
                    changes["event_start"] = [best.get("event_start"), event_start]
                if best.get("action") != (task.get("action") or ""):
                    changes["action"] = [best.get("action"), task.get("action") or ""]
                if best.get("steps") != (task.get("steps") or []):
                    changes["steps"] = [best.get("steps"), task.get("steps") or []]
                if best.get("title") != task.get("title"):
                    changes["title"] = [best.get("title"), task.get("title")]
                if best.get("recurrence") != recurrence:
                    changes["recurrence"] = [best.get("recurrence"), recurrence]
                if len(merged_evidence) != len(existing_evidence):
                    changes["evidence_count"] = [len(existing_evidence), len(merged_evidence)]
                timing_changed = any(
                    _time_key(best.get(field)) != _time_key(point)
                    for field, point in (("deadline", deadline), ("event_start", event_start))
                )
                if timing_changed:
                    self.conn.execute(
                        """UPDATE tasks SET snoozed_until=NULL, review_confirmed=0,
                           confirmed_at=NULL WHERE id=?""", (best["id"],)
                    )
                self.conn.execute(
                    """
                    UPDATE tasks SET
                        updated_at = ?, last_seen_at = ?, ai_status = ?, ai_category = ?,
                        title = ?, action = ?, steps_json = ?, deadline_json = ?,
                        event_start_json = ?, deadline_at = ?, event_at = ?,
                        relevance_reason = ?, confidence = ?, review_flags_json = ?,
                        uncertainties_json = ?, recurrence_json = ?, evidence_json = ?
                    WHERE id = ?
                    """,
                    (
                        at,
                        at,
                        ai_status,
                        ai_category,
                        *common[:7],
                        *common[7:],
                        json.dumps(merged_evidence, ensure_ascii=False),
                        best["id"],
                    ),
                )
                if changes:
                    self._record_task_event_tx(best["id"], "updated", at, changes)
                else:
                    self._record_task_event_tx(best["id"], "reconfirmed", at, {})
                best.update(
                    {
                        "updated_at": at,
                        "last_seen_at": at,
                        "ai_status": ai_status,
                        "ai_category": ai_category,
                        "title": task.get("title") or "",
                        "action": task.get("action") or "",
                        "steps": task.get("steps") or [],
                        "deadline": deadline,
                        "event_start": event_start,
                        "relevance_reason": task.get("relevance_reason") or "",
                        "confidence": float(task.get("confidence") or 0.0),
                        "review_flags": task.get("review_flags") or [],
                        "uncertainties": task.get("uncertainties") or [],
                        "evidence": merged_evidence,
                        "recurrence": recurrence,
                    }
                )
                match_index.refresh(best)
                if category:
                    self.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
                                      ("category:" + best["id"], category))
                updated += 1
                continue

            task_id = str(task.get("id") or "")
            if not task_id:
                continue
            if task_id in match_index.by_id:
                # Extremely defensive: id collision should normally match via id.
                suffix = hashlib.sha256(repr(sorted(_conversation_keys(task))).encode()).hexdigest()[:12]
                task_id = f"{task_id}-{suffix}"
            self.conn.execute(
                """
                INSERT INTO tasks (
                    id, created_at, updated_at, last_seen_at, ai_status, ai_category,
                    title, action, steps_json, deadline_json, event_start_json,
                    deadline_at, event_at, relevance_reason, confidence,
                    review_flags_json, uncertainties_json, recurrence_json, evidence_json, user_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
                """,
                (
                    task_id,
                    at,
                    at,
                    at,
                    ai_status,
                    ai_category,
                    *common,
                    json.dumps(evidence_in, ensure_ascii=False),
                ),
            )
            if category:
                self.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES (?,?)",
                                  ("category:" + task_id, category))
            self._record_task_event_tx(
                task_id,
                "created",
                at,
                {"ai_status": ai_status, "title": task.get("title") or ""},
            )
            existing.append(
                {
                    "id": task_id,
                    "updated_at": at,
                    "last_seen_at": at,
                    "ai_status": ai_status,
                    "ai_category": ai_category,
                    "title": task.get("title") or "",
                    "action": task.get("action") or "",
                    "steps": task.get("steps") or [],
                    "deadline": deadline,
                    "event_start": event_start,
                    "relevance_reason": task.get("relevance_reason") or "",
                    "confidence": float(task.get("confidence") or 0.0),
                    "review_flags": task.get("review_flags") or [],
                    "uncertainties": task.get("uncertainties") or [],
                    "evidence": evidence_in,
                    "recurrence": recurrence,
                }
            )
            match_index.add(existing[-1])
            created += 1
        return created, updated

    # ── atomic sync commit and usage ──────────────────────────────────────

    def commit_success(
        self,
        *,
        source_id: int,
        until: float,
        analyzed_message_ids: Iterable[str],
        tasks: Iterable[TaskOut | dict[str, Any]],
        usage: dict[str, int] | None = None,
        batch_count: int = 0,
        batches_succeeded: int = 0,
        batches_cached: int = 0,
        new_count: int = 0,
        at: str | None = None,
        meta_updates: dict[str, str] | None = None,
    ) -> dict[str, int]:
        stamp = at or now_iso()
        analyzed_ids = list(analyzed_message_ids)
        usage = usage or {}
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                start_event = self.conn.execute("SELECT COALESCE(MAX(id),0) FROM task_events").fetchone()[0]
                if len(analyzed_ids)>1:
                    wanted=set(analyzed_ids)
                    ranked=[r[0] for r in self.conn.execute("SELECT id FROM messages WHERE source_id=? AND analysis_status='pending' ORDER BY ts,rowid",(source_id,)) if r[0] in wanted]
                    ranked_set=set(ranked)
                    analyzed_ids=ranked+[mid for mid in analyzed_ids if mid not in ranked_set]
                order = {mid:i for i,mid in enumerate(analyzed_ids)}
                ordered = sorted(tasks,key=lambda t:max((order.get(e.get("message_id"),-1) for e in _task_dict(t).get("evidence",[])),default=-1))
                created, updated = self._upsert_tasks_tx(ordered, stamp, set(analyzed_ids))
                notice_changes.scan_messages(self, source_id, analyzed_ids, stamp)
                from .journal import ledger
                ledger(self,source_id,analyzed_ids,[_task_dict(t) for t in ordered],start_event)
                for message_id in analyzed_ids:
                    self.conn.execute(
                        "UPDATE messages SET analysis_status='processed', processed_at=? WHERE id=? AND analysis_status='pending'",
                        (stamp, message_id),
                    )
                if batch_count > 0 or any(int(value or 0) for value in usage.values()):
                    self.conn.execute(
                        """
                        INSERT INTO ai_usage (
                            at, source_id, batches, batches_succeeded, batches_cached,
                            prompt_tokens, completion_tokens, prompt_cache_hit_tokens,
                            total_tokens, error_count
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                        """,
                        (
                            stamp,
                            source_id,
                            batch_count,
                            batches_succeeded,
                            batches_cached,
                            int(usage.get("prompt_tokens") or 0),
                            int(usage.get("completion_tokens") or 0),
                            int(usage.get("prompt_cache_hit_tokens") or 0),
                            int(usage.get("total_tokens") or 0),
                        ),
                    )
                self.conn.execute(
                    """
                    INSERT INTO source_state (
                        source_id, last_until, last_attempt_at, last_success_at,
                        status, error_code, error_message, last_new_messages,
                        last_analyzed_messages
                    ) VALUES (?, ?, ?, ?, 'ok', NULL, NULL, ?, ?)
                    ON CONFLICT(source_id) DO UPDATE SET
                        last_until = CASE
                            WHEN source_state.last_until IS NULL OR excluded.last_until > source_state.last_until
                            THEN excluded.last_until ELSE source_state.last_until END,
                        last_attempt_at = excluded.last_attempt_at,
                        last_success_at = excluded.last_success_at,
                        status = 'ok',
                        error_code = NULL,
                        error_message = NULL,
                        last_new_messages = excluded.last_new_messages,
                        last_analyzed_messages = excluded.last_analyzed_messages
                    """,
                    (
                        source_id,
                        float(until),
                        stamp,
                        stamp,
                        int(new_count),
                        len(analyzed_ids),
                    ),
                )
                if meta_updates:
                    for key, value in meta_updates.items():
                        self.conn.execute(
                            """INSERT INTO app_meta(key, value) VALUES (?, ?)
                               ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                            (key, value),
                        )
                self.conn.execute("DELETE FROM app_meta WHERE key=?", (f"analysis:{source_id}",))
                if meta_updates and f"visual_coverage:{source_id}" in meta_updates:
                    self.conn.execute("DELETE FROM app_meta WHERE key=?", (f"capture:{source_id}",))
                briefing.record_tx(self, source_id, start_event, len(analyzed_ids))
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
        return {"created": created, "updated": updated, "analyzed": len(analyzed_ids)}

    def save_manual_tasks(
        self, tasks: Iterable[TaskOut | dict[str, Any]], *, at: str | None = None, category: str = ""
    ) -> dict[str, int]:
        """Upsert user-entered tasks without touching any source cursor."""

        stamp = at or now_iso()
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                created, updated = self._upsert_tasks_tx(tasks, stamp, category=category)
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
        return {"created": created, "updated": updated}

    def record_usage(
        self,
        *,
        source_id: int | None,
        usage: dict[str, int],
        batch_count: int = 0,
        batches_succeeded: int = 0,
        batches_cached: int = 0,
        error_count: int = 0,
        at: str | None = None,
    ) -> None:
        stamp = at or now_iso()
        with self._lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO ai_usage (
                    at, source_id, batches, batches_succeeded, batches_cached,
                    prompt_tokens, completion_tokens, prompt_cache_hit_tokens,
                    total_tokens, error_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stamp,
                    source_id,
                    batch_count,
                    batches_succeeded,
                    batches_cached,
                    int(usage.get("prompt_tokens") or 0),
                    int(usage.get("completion_tokens") or 0),
                    int(usage.get("prompt_cache_hit_tokens") or 0),
                    int(usage.get("total_tokens") or 0),
                    int(error_count or 0),
                ),
            )

    # ── user actions ───────────────────────────────────────────────────────

    @contextmanager
    def _write_scope(self):
        with self._lock:
            if self.conn.in_transaction:
                yield
                return
            with self.conn:
                self.conn.execute("BEGIN IMMEDIATE")
                yield

    def bulk(self, ids, action, undo=None, *, snooze_until=None):
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 500
                or not all(isinstance(i,str) for i in ids) or len(set(ids)) != len(ids)
                or action not in ("done","dismissed","snooze","undo","clear_done","restore_done")):
            raise ValueError("批量操作参数错误")
        with self._write_scope():
            now = datetime.now(SHANGHAI)
            before = {}
            selected = frozenset(ids)
            can_undo = action != "undo"
            if action == "undo":
                saved = json.loads(self.get_meta("bulk_undo") or "{}")
                if not undo or undo != saved.get("token") or ids != saved.get("ids"):
                    raise ValueError("这次批量操作已过期")
            for tid in ids:
                task = self.get_task(tid)
                if not task:
                    raise ValueError("任务已不存在")
                if action == "undo":
                    seq = self.conn.execute("SELECT max(id) FROM task_events WHERE task_id=?", (tid,)).fetchone()[0]
                    if seq != saved["after"][tid]:
                        raise ValueError("任务发生变化，无法批量撤销")
                    if saved.get("action") == "clear_done":
                        if not task["cleared_at"] or task["user_status"] != "done":
                            raise ValueError("任务发生变化，无法批量撤销")
                        self.conn.execute("DELETE FROM cleared_tasks WHERE task_id=?", (tid,))
                        self._record_task_event_tx(tid, "user_unclear", now_iso(), {})
                        continue
                    if saved.get("action") == "restore_done":
                        if (task["user_status"] != "open" or task.get("cleared_at")
                                or (task.get("recurrence") or {}).get("last_next_task_id")):
                            raise ValueError("任务发生变化，无法批量撤销")
                        # Restore the original timestamp, without creating a
                        # new user_done event that would re-credit study time.
                        stamp = now_iso()
                        self.conn.execute(
                            "UPDATE tasks SET user_status='done', completed_at=?, updated_at=? WHERE id=?",
                            (saved["before"][tid], stamp, tid),
                        )
                        self._record_task_event_tx(tid, "user_restore_undone", stamp, {})
                        continue
                    if task["user_status"] != "open":
                        self.set_user_status(tid, "open")
                    self.snooze_task(tid, saved["before"][tid])
                    continue
                required = "done" if action in ("clear_done", "restore_done") else "open"
                if task["user_status"] != required or task.get("cleared_at"):
                    raise ValueError("任务状态已改变，请刷新后重试")
                if action == "clear_done":
                    stamp = now_iso()
                    self.conn.execute("INSERT INTO cleared_tasks(task_id,cleared_at) VALUES (?,?)", (tid, stamp))
                    self._record_task_event_tx(tid, "user_clear", stamp, {})
                    continue
                if action == "restore_done":
                    before[tid] = task["completed_at"]
                    # Reopening a recurring task can remove an untouched next
                    # occurrence and relink prep tasks. A simple status undo
                    # cannot safely reconstruct those side effects.
                    if (task.get("recurrence") or {}).get("last_next_task_id"):
                        can_undo = False
                    self.set_user_status(tid, "open", preserve_next_ids=selected)
                    continue
                before[tid] = task["snoozed_until"]
                if action == "snooze":
                    # Same rule as the single-item endpoint: the requested
                    # snooze is clamped by the next unfinished plan period and
                    # by the official-time protection.
                    requested = snooze_until or (now + timedelta(days=1))
                    until = clamp_snooze_until(task, requested, now)
                    if until <= now:
                        raise ValueError("存在已过期或不足一小时的事项，整批未修改")
                    self.snooze_task(tid, until.isoformat(timespec="seconds"))
                else:
                    self.set_user_status(tid, action)
            self.conn.execute("DELETE FROM app_meta WHERE key='bulk_undo'")
            if can_undo:
                token = os.urandom(16).hex()
                after = {i:self.conn.execute("SELECT max(id) FROM task_events WHERE task_id=?", (i,)).fetchone()[0] for i in ids}
                self.conn.execute("INSERT INTO app_meta VALUES ('bulk_undo',?)",
                                  (json.dumps(dict(token=token, action=action, ids=ids, before=before, after=after)),))
                return token

    def complete_task(self, task_id: str, *, at: str | None = None) -> dict[str, Any] | None:
        """Mark done and, for a recurring task, create its next occurrence."""

        stamp = at or now_iso()
        with self._write_scope():
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            old = self._row_to_task(row)
            if old["user_status"] == "done":
                return {"task": old, "next_task": None}
            self.conn.execute(
                "UPDATE tasks SET user_status='done', completed_at=?, dismissed_at=NULL, snoozed_until=NULL, updated_at=? WHERE id=?",
                (stamp, stamp, task_id))
            self._record_task_event_tx(task_id, "user_done", stamp, {})
            next_task = self._create_next_occurrence_tx(old, stamp)
            return {"task": self.get_task(task_id),
                    "next_task": self.get_task(next_task["id"]) if next_task else None}

    def _event_cap_for_task_tx(self, task_id: str, series_id: str) -> dict[str, Any] | None:
        """Return the linked-event preparation cap for this task/series."""
        from . import event_prep

        for event_id, link in event_prep.load_links(self).items():
            ids = set(event_prep.link_task_ids(link))
            if task_id not in ids and series_id not in ids:
                continue
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (event_id,)).fetchone()
            if row is not None:
                return event_occurrence_cap(self._row_to_task(row))
        return None

    def _create_next_occurrence_tx(
        self, old: dict[str, Any], stamp: str
    ) -> dict[str, Any] | None:
        rule = normalize_recurrence(old.get("recurrence"))
        if rule is None:
            return None
        if rule.get("independent") is True:
            # Daily tasks are pre-created as independent per-day occurrences;
            # completing/skipping one is local to that day and never creates a next.
            return None
        if rule.get("paused") is True or rule.get("ended") is True:
            # Series-level lifecycle: no new occurrence while paused/ended.
            return None
        now = datetime.fromisoformat(stamp)
        series_id = str(rule.get("series_id") or old["id"])
        rule["series_id"] = series_id
        # Resolve a wording-only end date (e.g. "到 1 月 5 日") once, against
        # this occurrence's date, and store the canonical inclusive date on
        # every following occurrence so the year cannot drift.
        anchor_for_limit = rule.get("anchor_date")
        if not anchor_for_limit:
            for key in ("deadline", "event_start"):
                point = old.get(key)
                if isinstance(point, dict) and point.get("at"):
                    try:
                        parsed = datetime.fromisoformat(str(point["at"]).replace("Z", "+00:00"))
                    except ValueError:
                        parsed = None
                    if parsed is not None:
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=SHANGHAI)
                        anchor_for_limit = parsed.astimezone(SHANGHAI).date().isoformat()
                        break
        if not anchor_for_limit:
            anchor_for_limit = now.date().isoformat()
        canonical_until = resolved_until_date(rule, anchor_for_limit)
        if canonical_until is not None:
            rule = {**rule, "until_date": canonical_until.isoformat()}
            rule.pop("until_month_day", None)
        has_deadline = isinstance(old.get("deadline"), dict)
        has_event = isinstance(old.get("event_start"), dict)
        try:
            deadline = advance_timepoint(old["deadline"], rule, now) if has_deadline else None
            event_start = advance_timepoint(old["event_start"], rule, now) if has_event else None
        except RecurrenceEnded:
            return None
        if (has_deadline and deadline is None) or (has_event and event_start is None):
            return None
        floating = deadline is None and event_start is None
        next_rule = rule
        upcoming = None
        if floating:
            # Deadline-free recurring tasks (e.g. daily preparation work) use
            # a date-only occurrence anchor.  Completing today's occurrence
            # creates the next one after today without inventing a deadline.
            anchor_text = rule.get("anchor_date")
            try:
                anchor = datetime.fromisoformat(
                    f"{anchor_text}T23:59:59+08:00"
                ) if anchor_text else None
            except ValueError:
                anchor = None
            if anchor is None:
                anchor = datetime.fromisoformat(
                    f"{now.date().isoformat()}T23:59:59+08:00"
                )
            try:
                upcoming = next_occurrence(rule, anchor, now)
            except (RecurrenceEnded, ValueError):
                return None
            next_rule = {**rule, "anchor_date": upcoming.date().isoformat()}
        # A linked preparation series may not outlive its event.  Date-only
        # prep occurrences may still use the event day; timed occurrences must
        # start no later than the event's own time.
        cap = self._event_cap_for_task_tx(old["id"], series_id)
        if cap is not None:
            if floating and upcoming is not None:
                if not within_event_cap(upcoming.date(), None, cap):
                    return None
            elif not floating:
                candidate_at = datetime.fromisoformat((deadline or event_start)["at"])
                if not within_event_cap(candidate_at.date(), candidate_at, cap):
                    return None
        next_rule["series_id"] = series_id
        if floating:
            identity = "|".join((series_id, next_rule["anchor_date"]))
        else:
            identity = "|".join((
                series_id,
                (deadline or {}).get("at") or "",
                (event_start or {}).get("at") or "",
            ))
        next_id = "t_rec_" + hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]
        parent_rule = {**rule, "last_next_task_id": next_id}
        self.conn.execute(
            "UPDATE tasks SET recurrence_json=? WHERE id=?",
            (json.dumps(parent_rule, ensure_ascii=False), old["id"]),
        )
        existing = self.conn.execute("SELECT * FROM tasks WHERE id=?", (next_id,)).fetchone()
        if existing is not None:
            return self._row_to_task(existing)
        new = dict(old)
        new.update({
            "id": next_id,
            "created_at": stamp,
            "updated_at": stamp,
            "last_seen_at": stamp,
            "deadline": deadline,
            "event_start": event_start,
            "recurrence": next_rule,
            "user_status": "open",
            "snoozed_until": None,
            "completed_at": None,
            "dismissed_at": None,
            "confirmed_at": stamp if old.get("review_confirmed") else None,
        })
        self.conn.execute(
            """
            INSERT INTO tasks (
                id, created_at, updated_at, last_seen_at, ai_status, ai_category,
                title, action, steps_json, deadline_json, event_start_json,
                deadline_at, event_at, relevance_reason, confidence,
                review_flags_json, uncertainties_json, evidence_json, recurrence_json,
                user_status, review_confirmed, confirmed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
            """,
            (
                next_id,
                stamp, stamp, stamp,
                old["ai_status"], old["ai_category"], old["title"], old["action"],
                json.dumps(old.get("steps") or [], ensure_ascii=False),
                json.dumps(deadline, ensure_ascii=False) if deadline is not None else None,
                json.dumps(event_start, ensure_ascii=False) if event_start is not None else None,
                (deadline or {}).get("at"),
                (event_start or {}).get("at"),
                old.get("relevance_reason") or "",
                float(old.get("confidence") or 0.0),
                json.dumps(old.get("review_flags") or [], ensure_ascii=False),
                json.dumps(old.get("uncertainties") or [], ensure_ascii=False),
                json.dumps(old.get("evidence") or [], ensure_ascii=False),
                json.dumps(next_rule, ensure_ascii=False),
                1 if old.get("review_confirmed") else 0,
                stamp if old.get("review_confirmed") else None,
            ),
        )
        self._record_task_event_tx(
            next_id, "recurrence_created", stamp,
            {"from_task_id": old["id"], "rule": next_rule},
        )
        self._record_task_event_tx(
            old["id"], "recurrence_next", stamp, {"next_task_id": next_id},
        )
        # A preparation task stays tied to its event across occurrences; the
        # done occurrence is history, the new open one carries prep_for.
        self._move_prep_link_tx(old["id"], next_id)
        return self._row_to_task(self.conn.execute("SELECT * FROM tasks WHERE id=?", (next_id,)).fetchone())

    def _move_prep_link_tx(self, from_task_id: str, to_task_id: str) -> None:
        """Keep event→prep metadata attached to the open recurring occurrence."""
        from . import event_prep

        rows = self.conn.execute(
            "SELECT key, value FROM app_meta WHERE key GLOB 'event_prep:*'"
        ).fetchall()
        for key, value in rows:
            try:
                record = json.loads(value)
            except (TypeError, ValueError):
                continue
            if not isinstance(record, dict):
                continue
            if from_task_id not in event_prep.link_task_ids(record):
                continue
            if record.get("task_id") == from_task_id:
                record["task_id"] = to_task_id
            # After an undo that kept an edited next occurrence, the reopened
            # occurrence is primary while the edited one lives in task_ids.
            # Completing that alias must still link the newly generated next.
            ids = [tid for tid in (record.get("task_ids") or []) if isinstance(tid, str)]
            if record.get("task_id") != to_task_id and to_task_id not in ids:
                ids.append(to_task_id)
            if ids or "task_ids" in record:
                record["task_ids"] = ids
            self.conn.execute(
                "UPDATE app_meta SET value=? WHERE key=?",
                (json.dumps(record, ensure_ascii=False), key),
            )

    def _relink_prep_tx(self, old_id: str, pointer_id: str, *, keep_pointer: bool) -> None:
        """Restore an undone occurrence's preparation association.

        If the auto-created next occurrence is untouched, undo removes it and
        the link returns to ``old_id``.  If it was edited or has a plan, keep
        it intact and link both: the reopened occurrence becomes the primary
        (so it keeps ``prep_for`` and stays visible today) while the edited
        next remains in ``task_ids``.
        """
        from . import event_prep

        rows = self.conn.execute(
            "SELECT key, value FROM app_meta WHERE key GLOB 'event_prep:*'"
        ).fetchall()
        for key, value in rows:
            try:
                record = json.loads(value)
            except (TypeError, ValueError):
                continue
            if not isinstance(record, dict):
                continue
            ids = event_prep.link_task_ids(record)
            if old_id not in ids and pointer_id not in ids:
                continue
            rest = [tid for tid in ids if tid not in {old_id, pointer_id}]
            if keep_pointer:
                rest.append(pointer_id)
            record["task_id"] = old_id
            record["task_ids"] = rest
            self.conn.execute(
                "UPDATE app_meta SET value=? WHERE key=?",
                (json.dumps(record, ensure_ascii=False), key),
            )

    def skip_occurrence(self, task_id: str, *, at: str | None = None) -> dict[str, Any] | None:
        """Skip only this occurrence; the series continues when it has a next.

        Daily independent copies are not chained: skipping one day leaves the
        other pre-created days untouched.  Weekly/monthly occurrences generate
        the next occurrence like a completion does, but the current one is
        recorded as dismissed (not done), so progress is not faked.
        """
        stamp = at or now_iso()
        with self._write_scope():
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            old = self._row_to_task(row)
            if old["user_status"] != "open":
                return {"task": old, "next_task": None}
            self.conn.execute(
                "UPDATE tasks SET user_status='dismissed', dismissed_at=?, completed_at=NULL, snoozed_until=NULL, updated_at=? WHERE id=?",
                (stamp, stamp, task_id),
            )
            self._record_task_event_tx(task_id, "user_dismissed", stamp, {"skipped": True})
            rule = normalize_recurrence(old.get("recurrence"))
            # Daily occurrences are materialised independently by
            # daily_instances.ensure_daily_occurrences; a legacy daily chain is
            # converted there.  Only weekly/monthly chains need an immediate
            # next occurrence on skip.
            next_task = (
                self._create_next_occurrence_tx(old, stamp)
                if rule is not None and rule.get("freq") != "daily"
                else None
            )
            return {
                "task": self.get_task(task_id),
                "next_task": self.get_task(next_task["id"]) if next_task else None,
            }

    def _series_members(self, task: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """All occurrences sharing this task's (freq, series_id)."""
        norm = normalize_recurrence(task.get("recurrence"))
        if norm is None:
            return []
        freq = norm["freq"]
        series_id = str(norm.get("series_id") or task["id"])
        members: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for other in self.list_tasks():
            other_norm = normalize_recurrence(other.get("recurrence"))
            if other_norm is None or other_norm.get("freq") != freq:
                continue
            if str(other_norm.get("series_id") or other["id"]) != series_id:
                continue
            members.append((other, other_norm))
        return members

    def _write_series_rule_tx(self, members, mutate) -> bool:
        changed = False
        for task, rule in members:
            updated = mutate(dict(rule))
            if updated != rule:
                self.conn.execute(
                    "UPDATE tasks SET recurrence_json=? WHERE id=?",
                    (json.dumps(updated, ensure_ascii=False), task["id"]),
                )
                changed = True
        return changed

    def set_series_paused(self, task_id: str, paused: bool, *, at: str | None = None) -> dict[str, Any] | None:
        """Pause/resume future generation without deleting any occurrence."""
        stamp = at or now_iso()
        with self._write_scope():
            task = self.get_task(task_id)
            if task is None:
                return None
            members = self._series_members(task)
            if not members:
                raise ValueError("这条事项不是重复系列")
            if paused and any(rule.get("ended") for _task, rule in members):
                raise ValueError("系列已结束，请先恢复系列")

            def mutate(rule: dict[str, Any]) -> dict[str, Any]:
                if paused:
                    rule["paused"] = True
                else:
                    rule.pop("paused", None)
                return rule

            if self._write_series_rule_tx(members, mutate):
                self._record_task_event_tx(
                    task_id, "user_series_paused" if paused else "user_series_resumed", stamp, {}
                )
            if not paused:
                from . import daily_instances
                daily_instances.ensure_daily_occurrences(self, now=datetime.fromisoformat(stamp))
            return self.get_task(task_id)

    def set_series_ended(self, task_id: str, ended: bool, *, at: str | None = None) -> dict[str, Any] | None:
        """End (or restore) a series without deleting any occurrence."""
        stamp = at or now_iso()
        with self._write_scope():
            task = self.get_task(task_id)
            if task is None:
                return None
            members = self._series_members(task)
            if not members:
                raise ValueError("这条事项不是重复系列")

            def mutate(rule: dict[str, Any]) -> dict[str, Any]:
                if ended:
                    rule["ended"] = True
                else:
                    rule.pop("ended", None)
                return rule

            if self._write_series_rule_tx(members, mutate):
                self._record_task_event_tx(
                    task_id, "user_series_ended" if ended else "user_series_restored", stamp, {}
                )
            if not ended:
                from . import daily_instances
                daily_instances.ensure_daily_occurrences(self, now=datetime.fromisoformat(stamp))
            return self.get_task(task_id)

    def set_series_end_date(self, task_id: str, until: Any, *, at: str | None = None) -> dict[str, Any] | None:
        """Set/clear the inclusive end date for every occurrence of the series."""
        stamp = at or now_iso()
        with self._write_scope():
            task = self.get_task(task_id)
            if task is None:
                return None
            members = self._series_members(task)
            if not members:
                raise ValueError("这条事项不是重复系列")
            normalized_until: str | None
            if until is None or (isinstance(until, str) and not until.strip()):
                normalized_until = None
            else:
                try:
                    parsed_until = datetime.fromisoformat(str(until).strip()).date()
                except ValueError:
                    raise ValueError("结束日期需为 YYYY-MM-DD（含当天）") from None
                normalized_until = parsed_until.isoformat()
            stamp_dt = datetime.fromisoformat(stamp)
            earliest = min(
                _recurrence_day(member, stamp_dt.date()) for member, _rule in members
            )
            previous = None
            for _member, rule in members:
                prev = resolved_until_date(rule, earliest)
                if prev is not None and (previous is None or prev < previous):
                    previous = prev

            def mutate(rule: dict[str, Any]) -> dict[str, Any]:
                if normalized_until is None:
                    rule.pop("until_date", None)
                    rule.pop("until_month_day", None)
                    rule["until_disabled"] = True
                else:
                    rule["until_date"] = normalized_until
                    rule.pop("until_month_day", None)
                    rule.pop("until_disabled", None)
                return rule

            if self._write_series_rule_tx(members, mutate):
                self._record_task_event_tx(
                    task_id, "user_series_end_date", stamp,
                    {
                        "until_date": normalized_until,
                        "previous": previous.isoformat() if previous else None,
                    },
                )
            if (normalize_recurrence(task.get("recurrence")) or {}).get("freq") == "daily":
                from . import daily_instances
                daily_instances.ensure_daily_occurrences(self, now=stamp_dt)
            return self.get_task(task_id)

    def set_user_status(
        self, task_id: str, status: str, *, at: str | None = None,
        preserve_next_ids: frozenset[str] = frozenset(),
    ) -> dict[str, Any] | None:
        if status not in {"open", "done", "dismissed"}:
            raise ValueError("status must be open, done or dismissed")
        if status == "done":
            result = self.complete_task(task_id, at=at)
            return result["task"] if result else None
        if status == "dismissed":
            # "忽略" now means skip only this occurrence.  For weekly/monthly
            # series the next occurrence is generated (the old behaviour
            # silently stopped the series); ending a series is explicit.
            result = self.skip_occurrence(task_id, at=at)
            return result["task"] if result else None
        stamp = at or now_iso()
        with self._write_scope():
            if status == "open":
                old = self.get_task(task_id)
                if old is not None:
                    if old.get("cleared_at"):
                        raise ValueError("任务已清理，请刷新后重试")
                    pointer = (old.get("recurrence") or {}).get("last_next_task_id")
                    if old["user_status"] in {"done", "dismissed"} and isinstance(pointer, str):
                        next_row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (pointer,)).fetchone()
                        if next_row is not None:
                            nxt = self._row_to_task(next_row)
                            has_plan = self.conn.execute(
                                "SELECT 1 FROM app_meta WHERE key=?", ("plan:" + pointer,)
                            ).fetchone() is not None
                            untouched = (
                                # A just-restored selection can have identical
                                # creation/update timestamps (second precision).
                                pointer not in preserve_next_ids
                                and nxt["user_status"] == "open"
                                and nxt.get("created_at") == nxt.get("updated_at")
                                and nxt.get("snoozed_until") is None
                                and not has_plan
                            )
                            if untouched:
                                # If this was a preparation task, restore its
                                # link (and drop the untouched next copy).
                                self._relink_prep_tx(task_id, pointer, keep_pointer=False)
                                self.conn.execute("DELETE FROM task_events WHERE task_id=?", (pointer,))
                                self.conn.execute("DELETE FROM tasks WHERE id=?", (pointer,))
                                self.conn.execute("DELETE FROM app_meta WHERE key=?", ("plan:" + pointer,))
                                rec = {k: v for k, v in old["recurrence"].items() if k != "last_next_task_id"}
                                self.conn.execute(
                                    "UPDATE tasks SET recurrence_json=? WHERE id=?",
                                    (json.dumps(rec, ensure_ascii=False), task_id),
                                )
                                self._record_task_event_tx(
                                    task_id, "recurrence_undone", stamp, {"next_task_id": pointer}
                                )
                            else:
                                # Preserve the edited/planned next occurrence
                                # and keep BOTH occurrences associated with the
                                # preparation event (old one becomes primary).
                                self._relink_prep_tx(task_id, pointer, keep_pointer=True)
                self.conn.execute(
                    "UPDATE tasks SET user_status='open', completed_at=NULL, dismissed_at=NULL, snoozed_until=NULL, updated_at=? WHERE id=?",
                    (stamp, task_id),
                )
            row = self.conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            self._record_task_event_tx(task_id, f"user_{status}", stamp, {})
            return self._row_to_task(self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())

    def snooze_task(self, task_id: str, until_iso: str | None, *, at: str | None = None) -> dict[str, Any] | None:
        stamp = at or now_iso()
        with self._write_scope():
            cur = self.conn.execute(
                "UPDATE tasks SET snoozed_until=?, updated_at=? WHERE id=?",
                (until_iso, stamp, task_id),
            )
            if cur.rowcount == 0:
                return None
            self._record_task_event_tx(task_id, "user_snooze", stamp, {"until": until_iso})
            return self._row_to_task(self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())

    def set_review_confirmed(self, task_id: str, confirmed: bool, *, at: str | None = None) -> dict[str, Any] | None:
        stamp = at or now_iso()
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE tasks SET review_confirmed=?, confirmed_at=?, updated_at=? WHERE id=?",
                (1 if confirmed else 0, stamp if confirmed else None, stamp, task_id),
            )
            if cur.rowcount == 0:
                return None
            self._record_task_event_tx(
                task_id, "user_confirm" if confirmed else "user_unconfirm", stamp, {}
            )
            return self._row_to_task(self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())

    def override_deadline(self, task_id: str, at_iso: str, *, at: str | None = None) -> dict[str, Any] | None:
        stamp = at or now_iso()
        with self._lock, self.conn:
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            deadline = _json_or(row["deadline_json"], None)
            if not isinstance(deadline, dict):
                deadline = {"raw": "", "at": None, "precision": "datetime"}
            deadline["manual"] = True
            deadline["at"] = at_iso
            deadline["precision"] = "datetime"
            self.conn.execute(
                "UPDATE tasks SET deadline_json=?, deadline_at=?, snoozed_until=NULL, review_confirmed=1, confirmed_at=?, updated_at=? WHERE id=?",
                (json.dumps(deadline, ensure_ascii=False), at_iso, stamp, stamp, task_id),
            )
            self._record_task_event_tx(task_id, "user_deadline", stamp, {"at": at_iso})
            return self._row_to_task(self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())

    _EDITABLE_FIELDS = (
        "title", "action", "steps", "deadline", "event_start", "recurrence", "uncertainties",
    )

    @staticmethod
    def _edit_changes(old: dict[str, Any], values: dict[str, Any]) -> dict[str, list[Any]]:
        changes: dict[str, list[Any]] = {}
        for field in Store._EDITABLE_FIELDS:
            before = old.get(field)
            if field in ("steps", "uncertainties"):
                before = before or []
            if before != values[field]:
                changes[field] = [before, values[field]]
        return changes

    def _apply_edit_tx(
        self,
        old: dict[str, Any],
        values: dict[str, Any],
        stamp: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> tuple[int | None, dict[str, list[Any]]]:
        """Write a manual edit inside the caller's transaction.

        Only the fields the user actually edited are written.  In particular
        an edit must not silently confirm a review item or cancel a snooze:
        review_confirmed/confirmed_at and snoozed_until have their own
        explicit endpoints and stay untouched here.
        """
        changes = self._edit_changes(old, values)
        if not changes:
            return None, {}
        self.conn.execute(
            """
            UPDATE tasks SET
                title=?, action=?, steps_json=?, deadline_json=?, event_start_json=?,
                deadline_at=?, event_at=?, recurrence_json=?, uncertainties_json=?,
                updated_at=?
            WHERE id=?
            """,
            (
                values["title"],
                values["action"],
                json.dumps(values["steps"], ensure_ascii=False),
                json.dumps(values["deadline"], ensure_ascii=False) if values["deadline"] is not None else None,
                json.dumps(values["event_start"], ensure_ascii=False) if values["event_start"] is not None else None,
                (values["deadline"] or {}).get("at"),
                (values["event_start"] or {}).get("at"),
                json.dumps(values["recurrence"], ensure_ascii=False) if values["recurrence"] else None,
                json.dumps(values["uncertainties"], ensure_ascii=False),
                stamp,
                old["id"],
            ),
        )
        detail: dict[str, Any] = {"changes": changes}
        if extra:
            detail.update(extra)
        event_id = self._record_task_event_tx(old["id"], "user_edit", stamp, detail)
        return event_id, changes

    def edit_task(
        self,
        task_id: str,
        *,
        title: str,
        action: str,
        steps: list[str],
        deadline: dict[str, Any] | None,
        event_start: dict[str, Any] | None,
        recurrence: dict[str, Any] | None,
        uncertainties: list[str] | None = None,
        expected=None,
        at: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Apply a manual edit, returning the task and optional edit metadata.

        ``meta`` receives ``changed`` and the new ``edit_id`` (or ``None`` for
        a no-op save).  A no-op save records an invisible edit-attempt event
        so that it cannot be confused with, or undo, an earlier real edit.
        """

        stamp = at or now_iso()
        with self._lock, self.conn:
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            old = self._row_to_task(row)
            if expected and any(old.get(k)!=expected.get(k) for k in ("user_status","title","action","steps","deadline","event_start","recurrence","uncertainties","snoozed_until","review_confirmed")):
                raise ValueError("保存期间任务发生变化，请重新核对后提交")
            values = {
                "title": title,
                "action": action,
                "steps": steps,
                "deadline": deadline,
                "event_start": event_start,
                "recurrence": recurrence,
                "uncertainties": old.get("uncertainties") or [] if uncertainties is None else uncertainties,
            }
            event_id, changes = self._apply_edit_tx(old, values, stamp)
            if not changes:
                self._record_task_event_tx(task_id, "edit_attempt", stamp, {"changed": False})
                if meta is not None:
                    meta.update({"changed": False, "edit_id": None})
                return old
            if meta is not None:
                meta.update({"changed": True, "edit_id": event_id})
            return self._row_to_task(self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())

    def undo_edit(self, task_id: str, edit_id: int, *, at: str | None = None) -> dict[str, Any] | None:
        """Undo one recorded edit, atomically and only if it is still safe.

        The caller must name the edit event to revert.  Undo is refused when
        the task saw a newer save/edit (including a no-change save) or when a
        changed field no longer has the value that edit left behind.
        """

        stamp = at or now_iso()
        with self._lock, self.conn:
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            old = self._row_to_task(row)
            target = self.conn.execute(
                "SELECT id, kind, detail_json FROM task_events WHERE id=? AND task_id=?",
                (int(edit_id), task_id),
            ).fetchone()
            if target is None or target["kind"] != "user_edit":
                raise ValueError("没有可以撤销的编辑记录")
            detail = _json_or(target["detail_json"], {})
            changes = detail.get("changes") if isinstance(detail, dict) else None
            if not isinstance(changes, dict) or not changes:
                raise ValueError("没有可以撤销的编辑记录")
            latest = self.conn.execute(
                """SELECT id FROM task_events
                   WHERE task_id=? AND kind IN ('user_edit','edit_attempt')
                   ORDER BY id DESC LIMIT 1""",
                (task_id,),
            ).fetchone()
            if latest is None or int(latest["id"]) != int(edit_id):
                raise EditUndoConflict("之后任务又有新的编辑或保存，不能撤销旧编辑")
            values = {field: old.get(field) for field in self._EDITABLE_FIELDS}
            for field, pair in changes.items():
                if field not in self._EDITABLE_FIELDS or not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError("没有可以撤销的编辑记录")
                if old.get(field) != pair[1]:
                    raise EditUndoConflict("后续修改与撤销冲突，原任务已保留")
                values[field] = pair[0]
            event_id, applied = self._apply_edit_tx(old, values, stamp, extra={"undo_of": int(edit_id)})
            if not applied:
                return old
            return self._row_to_task(self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())

    def task_history(self, task_id: str, limit: int = 30) -> list[dict[str, Any]]:
        """User-visible change history (newest first), excluding sync noise."""

        with self._lock:
            rows = self.conn.execute(
                """SELECT at, kind, detail_json FROM task_events
                   WHERE task_id=? AND (kind LIKE 'user_%' OR kind LIKE 'recurrence_%' OR kind GLOB 'notice_*')
                   ORDER BY id DESC LIMIT ?""",
                (task_id, limit),
            ).fetchall()
        return [
            {"at": row["at"], "kind": row["kind"], "detail": _json_or(row["detail_json"], {})}
            for row in rows
        ]

    def history_counts(self):
        with self._lock:
            return dict(self.conn.execute("""SELECT task_id,count(*) FROM task_events
                WHERE kind LIKE 'user_%' OR kind LIKE 'recurrence_%' OR kind GLOB 'notice_*'
                GROUP BY task_id"""))

    def task_history_count(self, task_id: str) -> int:
        with self._lock:
            row = self.conn.execute(
                """SELECT count(*) AS n FROM task_events
                   WHERE task_id=? AND (kind LIKE 'user_%' OR kind LIKE 'recurrence_%' OR kind GLOB 'notice_*')""",
                (task_id,),
            ).fetchone()
        return int(row["n"] if row else 0)

    def dismissed_habit_keys(self) -> set[str]:
        raw = self.get_meta("habit_dismissed", "[]")
        try:
            values = json.loads(raw or "[]")
        except (TypeError, json.JSONDecodeError):
            values = []
        return {str(value) for value in values} if isinstance(values, list) else set()

    def dismiss_habit(self, key: str) -> None:
        with self._lock:
            values = self.dismissed_habit_keys()
            values.add(key)
            self.set_meta(
                "habit_dismissed",
                json.dumps(sorted(values), ensure_ascii=False),
            )

    def reminder_sent_keys(self) -> set[str]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT key FROM app_meta WHERE key LIKE 'reminder_sent:%'"
            ).fetchall()
        return {str(row["key"]) for row in rows}

    def mark_reminder_sent(self, key: str) -> None:
        self.set_meta(key, "1")

    # ── usage & metadata ──────────────────────────────────────────────────

    def usage_since(self, since_iso: str) -> dict[str, int]:
        with self._lock:
            row = self.conn.execute(
                """
                SELECT COALESCE(SUM(batches), 0) AS batches,
                       COALESCE(SUM(batches_cached), 0) AS batches_cached,
                       COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                       COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                       COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(error_count), 0) AS error_count,
                       COUNT(*) AS calls
                FROM ai_usage WHERE at >= ?
                """,
                (since_iso,),
            ).fetchone()
        return {key: int(row[key] or 0) for key in row.keys()}

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def acknowledge_visual_clue(self, sid: int, clue_id: str) -> bool:
        from .coverage import acknowledge
        return acknowledge(self, sid, clue_id)

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO app_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def task_events(self, task_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT at, kind, detail_json FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [
            {"at": row["at"], "kind": row["kind"], "detail": _json_or(row["detail_json"], {})}
            for row in rows
        ]
