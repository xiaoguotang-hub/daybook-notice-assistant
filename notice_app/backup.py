"""Local SQLite backups, export-friendly metadata and daily rotation."""
from __future__ import annotations

import re
import os
import shutil
import threading
from contextlib import closing

_LOCK = threading.RLock()
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

SH = timedelta(hours=8)
BACKUP_NAME_RE = re.compile(r"notice_assistant-\d{8}-\d{6}(?:-\d+)?\.sqlite3")
MAX_BACKUPS = 30


def backup_dir_for(db_path: str | Path) -> Path:
    return Path(db_path).resolve().parent / "backups"


def _new_backup_path(db_path: str | Path) -> Path:
    folder = backup_dir_for(db_path)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = f"notice_assistant-{stamp}"
    target = folder / f"{base}.sqlite3"
    index = 2
    while target.exists():
        target = folder / f"{base}-{index}.sqlite3"
        index += 1
    return target


def _write_backup(source: sqlite3.Connection, db_path: str | Path) -> Path:
    with _LOCK:
        return _publish(source, db_path)


def _publish(source, db_path):
    target = _new_backup_path(db_path)
    if shutil.disk_usage(target.parent).free < 128*1024**2 + Path(db_path).stat().st_size*2:
        raise OSError("备份空间不足")
    temp = target.with_suffix(".partial")
    temp.unlink(missing_ok=True)
    dest = sqlite3.connect(str(temp), timeout=20)
    try:
        source.backup(dest)
        check = dest.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise sqlite3.DatabaseError(f"备份校验失败：{check}")
    except Exception:
        dest.close()
        temp.unlink(missing_ok=True)
        raise
    dest.close()
    try:
        with closing(sqlite3.connect(":memory:")) as restore, closing(sqlite3.connect(str(temp))) as src:
            src.backup(restore)
            if "recurrence_json" in {r[1] for r in restore.execute("PRAGMA table_info(tasks)")}:
                validate(restore)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    guard_rotation(db_path,target)
    prune_backups(db_path)
    external = os.environ.get("NOTICE_BACKUP_DIR","").strip()
    if external:
        folder=Path(external).expanduser()
        if not folder.is_absolute() or str(folder).startswith(chr(92)*2) or folder.resolve()==target.parent.resolve():
            raise ValueError("请为额外备份选择其他本地目录")
        folder.mkdir(parents=True,exist_ok=True)
        mirror=folder/target.name
        if mirror.exists():
            from uuid import uuid4
            mirror=folder/(target.stem+"-"+str(uuid4().int)+target.suffix)
        temp=mirror.with_suffix(".partial")
        with target.open("rb") as src,temp.open("xb") as dst:
            shutil.copyfileobj(src,dst)
            dst.flush()
            os.fsync(dst.fileno())
        with closing(sqlite3.connect(temp.as_uri()+"?mode=ro",uri=True)) as copy:
            validate(copy)
        temp.replace(mirror)
    return target


def validate(conn):
    required = {"tasks","task_events","messages","sources","source_state","app_meta","ai_usage","unresolved_media"}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if (not required <= tables or conn.execute("PRAGMA foreign_key_check").fetchone()
            or conn.execute("PRAGMA quick_check").fetchone()[0] != "ok"):
        raise ValueError("恢复检查失败，表结构或引用错误")
    version = conn.execute("SELECT value FROM app_meta WHERE key='schema_version'").fetchone()
    if not version or version[0] != "2":
        raise ValueError("备份版本不兼容")
    conn.execute("SELECT recurrence_json,evidence_json,deadline_json FROM tasks LIMIT 1")
    from .integrity import trial
    trial(conn)


def create_backup(db_path: str | Path) -> Path:
    source = sqlite3.connect(str(db_path), timeout=20)
    try:
        return _write_backup(source, db_path)
    finally:
        source.close()


def _inspect(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": path.name,
        "created_at": datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
        "size": path.stat().st_size,
        "restorable": False,
    }
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            result["restorable"] = "recurrence_json" in cols and conn.execute(
                "SELECT count(*) FROM tasks"
            ).fetchone()[0] >= 0
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    return result


def protect(db_path,name,pin):
    if not isinstance(name,str) or not BACKUP_NAME_RE.fullmatch(name) or type(pin)!=bool:
        raise ValueError()
    with _LOCK:
        file=backup_dir_for(db_path)/name
        if not file.is_file():
            raise ValueError()
        marker=file.with_suffix(".keep")
        if pin:
            marker.touch()
        else:
            marker.unlink(missing_ok=True)


def signature(path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        return (db.execute("SELECT count(*) FROM tasks").fetchone()[0],
                db.execute("SELECT count(*) FROM sources WHERE source='wechat'").fetchone()[0],
                db.execute("SELECT count(*) FROM app_meta WHERE key GLOB 'plan:*'").fetchone()[0],
                db.execute("SELECT count(*) FROM tasks WHERE user_status='open'").fetchone()[0],
                path.stat().st_size)


def guard_rotation(db_path,target):
    folder=target.parent
    prior=sorted((p for p in folder.glob("*.sqlite3") if p!=target and BACKUP_NAME_RE.fullmatch(p.name)),
                 key=lambda p:p.stat().st_mtime_ns,reverse=True)
    if not prior:
        return
    previous=prior[0]
    try:
        before,after=signature(previous),signature(target)
        reasons=[label for label,a,b,minimum in zip(("任务骤减","微信群减少","计划减少","大量任务已处理","文件体积骤减"),before,after,(2,1,1,6,1)) if a>=minimum and b*2<=a]
    except (OSError,sqlite3.Error):
        reasons=["历史快照无法比较"]
    if reasons:
        protect(db_path,previous.name,True)
        (folder/"rotation.alert").write_text("、".join(reasons)+"，已保护 "+previous.name+" 并暂停轮换",encoding="utf8")


def list_backups(db_path: str | Path, limit: int = 38) -> list[dict[str, Any]]:
    folder = backup_dir_for(db_path)
    if not folder.is_dir():
        return []
    files = [p for p in folder.iterdir() if p.is_file() and BACKUP_NAME_RE.fullmatch(p.name)]
    files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return [dict(_inspect(path),protected=path.with_suffix(".keep").exists()) for i,path in enumerate(files)
            if i<limit or path.with_suffix(".keep").exists()]


def prune_backups(db_path: str | Path, keep: int = MAX_BACKUPS) -> None:
    folder = backup_dir_for(db_path)
    if not folder.is_dir():
        return
    files = [p for p in folder.iterdir() if p.is_file() and BACKUP_NAME_RE.fullmatch(p.name)]
    files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    if (folder/"rotation.alert").exists():
        return
    weeks = set()
    for i, path in enumerate(files):
        week = datetime.fromtimestamp(path.stat().st_mtime).isocalendar()[:2]
        if len(weeks) < 8 and week not in weeks:
            weeks.add(week)
        elif i >= keep and not path.with_suffix(".keep").exists():
            path.unlink(missing_ok=True)


def restore_safely(store, source):
    # Creating the safety copy may rotate the oldest selectable backup.
    with store._lock, _LOCK:
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True)) as original:
            validate(original)
            with closing(sqlite3.connect(":memory:")) as copy:
                original.backup(copy)
                safety = create_backup(store.path)
                store.restore_from_backup(copy)
                return safety


def maybe_daily_backup(store: Any) -> Path | None:
    """Once per local day, before anything else in the daemon."""

    today = datetime.now().date().isoformat()
    if store.get_meta("auto_backup_date") == today:
        return None
    if not Path(store.path).is_file():
        return None
    from .reliability import count
    try:
        target = create_backup(store.path)
    except Exception:
        count(store,backups=1)
        raise
    count(store,backups=1,verified=1)
    store.set_meta("auto_backup_date", today)
    return target
