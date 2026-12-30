"""Command line for the local dashboard, background sync and autostart."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from notice_parser.client import DeepSeekClient
from notice_parser.config import ConfigError, Settings
from notice_parser.profiles import ProfileError

from . import autostart as autostart_mod
from .backup import maybe_daily_backup
from .exporter import ChatlogKeeper, ExporterError
from .runtime import RuntimeState
from .reminders import ReminderWorker
from .server import AppContext, make_server
from .store import Store, now_iso
from .sync import SyncService
from .visual import group_row as visual_group_row, is_visual
from .worker import SyncWorker
from .paths import PROJECT_ROOT


LOG = logging.getLogger("notice_app")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


class _SyncProgress:
    """Console progress + a heartbeat so a slow OCR page never looks frozen."""

    def __init__(self, interval: float = 3.0) -> None:
        self._interval = interval
        self._lock = threading.Lock()
        self._print_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False
        self._last_at = 0.0
        self._group_started_at = 0.0

    def __enter__(self) -> "_SyncProgress":
        self._thread = threading.Thread(
            target=self._heartbeat, name="notice-sync-progress", daemon=True
        )
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    def _say(self, text: str) -> None:
        with self._print_lock:
            print(text, flush=True)

    def __call__(self, text: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._last_at = now
            if text.startswith("正在读取微信："):
                self._active = True
                self._group_started_at = now
            elif text.startswith("微信窗口读取结束"):
                self._active = False
        self._say(text)

    def _heartbeat(self) -> None:
        while not self._stop.wait(0.5):
            with self._lock:
                if not self._active or time.monotonic() - self._last_at < self._interval:
                    continue
                self._last_at = time.monotonic()
                elapsed = int(time.monotonic() - self._group_started_at)
            self._say(f"  … 仍在读取中（已过 {elapsed} 秒，请勿操作鼠标键盘）")


def _load_environment() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        # The UI writes this local .env as the live configuration source.
        # A parent desktop process can still carry values loaded before the
        # edit; without override the child daemon would resurrect the old key
        # after a restart. Let the local file win over inherited values.
        load_dotenv(dotenv_path=env_path, override=True)


def _port_from_env(default: int = DEFAULT_PORT) -> int:
    try:
        return int(os.environ.get("NOTICE_ASSISTANT_PORT", default))
    except (TypeError, ValueError):
        return default


def _setup_logging(daemon: bool) -> None:
    level = logging.DEBUG if os.environ.get("NOTICE_ASSISTANT_DEBUG") else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(level)
    if daemon:
        log_dir = PROJECT_ROOT / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_dir / "daemon.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(fmt)
        root.addHandler(handler)
    else:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(fmt)
        root.addHandler(handler)


def _add_common_source_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", choices=["wechat", "qq"], required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--conversation-id", required=True)
    parser.add_argument("--name", required=True, help="显示用群名")
    parser.add_argument("--conversation-type", choices=["group", "direct"], default="group")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="notice-assistant",
        description="通知助手：本地网页事务台 + 登录后自动同步。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    daemon = sub.add_parser("daemon", help="启动本地网页服务和后台同步线程")
    daemon.add_argument("--port", type=int, default=_port_from_env())
    daemon.add_argument("--no-worker", action="store_true", help="只启动页面，不自动同步（调试用）")

    sub.add_parser("sync-once", help="执行一轮同步后退出（调试用）")

    sources = sub.add_parser("sources", help="管理要监听的群")
    source_sub = sources.add_subparsers(dest="source_command", required=True)
    src_list = source_sub.add_parser("list", help="列出已配置的来源")
    src_discover = source_sub.add_parser("discover", help="用 chatlog-keeper 列出本机账号和会话（仅元数据）")
    src_discover.add_argument("--source", choices=["wechat", "qq"], required=True)
    src_add = source_sub.add_parser("add", help="添加一个要监听的会话")
    _add_common_source_args(src_add)
    src_visual = source_sub.add_parser("add-visual", help="添加一个微信视觉监听群（只读窗口 OCR）")
    src_visual.add_argument("--name", required=True, help="微信群全名（不含末尾人数）")
    src_remove = source_sub.add_parser("remove", help="停止监听并删除来源及其状态")
    src_remove.add_argument("--id", type=int, required=True)
    src_toggle = source_sub.add_parser("enable", help="启用来源")
    src_toggle.add_argument("--id", type=int, required=True)
    src_disable = source_sub.add_parser("disable", help="停用来源")
    src_disable.add_argument("--id", type=int, required=True)

    auto = sub.add_parser("autostart", help="管理 Windows 登录后的自启动")
    auto.add_argument("action", choices=["status", "enable", "disable"])

    key = sub.add_parser("key", help="一次性从本机客户端获取数据库密钥（通常在首次配置时运行）")
    key_sub = key.add_subparsers(dest="key_command", required=True)
    key_extract = key_sub.add_parser("extract", help="按 chatlog-keeper 的说明提取密钥")
    key_extract.add_argument("--source", choices=["wechat", "qq"], required=True)
    key_extract.add_argument(
        "--method",
        choices=["passive", "auto", "active"],
        default="passive",
        help="默认 passive（只读扫描）；auto/active 风险更高，请先阅读 README",
    )

    sub.add_parser("open", help="在默认浏览器打开本地事务台")
    return parser


def _svc(store: Store, settings: Settings, *, extractor=None, exporter=None) -> SyncService:
    return SyncService(
        store,
        profile_path=PROJECT_ROOT / "config" / "profile.json",
        settings=settings,
        exporter=exporter or ChatlogKeeper(project_root=PROJECT_ROOT),
        extractor=extractor,
    )


def _cmd_daemon(args: argparse.Namespace) -> int:
    _load_environment()
    _setup_logging(daemon=True)
    config_error = None
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        config_error = str(exc)
        settings = Settings(api_key=None)
    import sqlite3
    recovered=False
    try:
        store = Store()
    except (sqlite3.DatabaseError,ValueError):
        from .recovery import recovery_mode
        from .store import default_db_path
        recovery_mode(default_db_path(),int(args.port))
        store=Store()
        recovered=True
    try:
        maybe_daily_backup(store)
    except Exception:
        LOG.exception("自动备份失败（不影响启动）")
    runtime = RuntimeState()
    exporter = ChatlogKeeper(project_root=PROJECT_ROOT)
    profile_path = PROJECT_ROOT / "config" / "profile.json"
    service = SyncService(
        store,
        profile_path=profile_path,
        settings=settings,
        exporter=exporter,
    )
    worker = None
    if config_error:
        runtime.update(last_error="配置错误，暂停同步：" + config_error, phase="stopped")
    elif not args.no_worker:
        worker = SyncWorker(store, service, runtime)
        worker.manual_only=recovered
    else:
        runtime.update(phase="no_worker", worker_running=False)
    ctx = AppContext(
        store=store,
        runtime=runtime,
        settings=settings,
        profile_path=profile_path,
        env_path=PROJECT_ROOT / ".env",
        worker=worker,
        autostart_info=autostart_mod.autostart_info(),
    )
    try:
        server = make_server(ctx, host=DEFAULT_HOST, port=int(args.port))
    except OSError as exc:
        # Most likely another daemon instance already owns the port.
        LOG.warning("无法绑定本地页面端口 %s：%s；可能已有实例在运行。", args.port, exc)
        store.close()
        return 0

    if server.fileno()<0 or not store.conn.execute("SELECT 1").fetchone():
        raise RuntimeError("本地服务初始化失败")
    if store.get_meta("daemon_alive"):
        LOG.warning("unclean_shutdown previous_start=%s",store.get_meta("daemon_alive"))
    store.set_meta("daemon_alive",now_iso())
    runtime.update(exporter=exporter.describe(), port=int(server.server_address[1]))
    LOG.info("通知助手已启动：http://%s:%s", DEFAULT_HOST, server.server_address[1])
    if worker is not None:
        worker.start()
    reminders = ReminderWorker(store)
    reminders.start()
    from .maintenance import Maintenance
    maintenance = Maintenance(store, runtime, worker, reminders, settings)
    maintenance.start()
    from .supervisor import Supervisor
    supervisor = Supervisor(ctx, service, reminders, maintenance)
    server.service_actions = supervisor.check
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        LOG.info("通知助手正在停止…")
        worker, reminders, maintenance = ctx.worker, supervisor.reminders, supervisor.maintenance
        if worker is not None:
            worker.stop()
            worker.join(timeout=5)
        maintenance.halt.set()
        maintenance.join(timeout=10)
        reminders.stop()
        reminders.join(timeout=2)
        server.shutdown()
        server.server_close()
        if sys.exc_info()[0] is None:
            store.set_meta("daemon_alive","")
        store.close()
    return 0


def _cmd_sync_once(_args: argparse.Namespace) -> int:
    _load_environment()
    _setup_logging(daemon=False)
    settings = Settings.from_env()
    try:
        settings.require_api_key()
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    store = Store()
    exporter = ChatlogKeeper(project_root=PROJECT_ROOT)
    if not exporter.available:
        print("错误：没有找到 chatlog-keeper。", file=sys.stderr)
        store.close()
        return 2
    service = SyncService(
        store,
        profile_path=PROJECT_ROOT / "config" / "profile.json",
        settings=settings,
        exporter=exporter,
    )
    try:
        from .wechat_screen import WeChatScreen

        enabled = store.list_sources(enabled_only=True)
        if any(is_visual(source) for source in enabled):
            print(
                "微信视觉读取会切到微信前台并打开白名单群；期间请不要操作鼠标键盘。",
                flush=True,
            )
        with _SyncProgress() as progress:
            summaries = service.sync_all(
                visual_screen_factory=lambda: WeChatScreen(),
                progress=progress,
            )
    finally:
        store.close()
    if not summaries:
        print("没有启用的监听群。先运行 sources discover / sources add。")
        return 0
    failed = 0
    for summary in summaries:
        if summary.ok:
            print(
                f"[OK] {summary.conversation_name}: 新消息 {summary.new_messages}，"
                f"分析 {summary.analyzed_messages}，新建 {summary.created}，更新 {summary.updated}，"
                f"tokens {summary.total_tokens}"
            )
            if summary.warning:
                print(f"  警告：{summary.warning}")
        else:
            failed += 1
            print(
                f"[ERROR] {summary.conversation_name}: {summary.error_code} — {summary.error_message}",
                file=sys.stderr,
            )
    return 0 if failed == 0 else 3


def _cmd_sources(args: argparse.Namespace) -> int:
    _load_environment()
    store = Store()
    try:
        if args.source_command == "list":
            sources = store.list_sources()
            if not sources:
                print("还没有配置监听群。")
                return 0
            for s in sources:
                state = s.get("state") or {}
                print(
                    f"#{s['id']} [{'微信视觉' if is_visual(s) else s['source']}] {s['conversation_name']} "
                    f"(conversation_id={s['conversation_id']}, account={s['account_id']}) "
                    f"enabled={bool(s['enabled'])} status={state.get('status', 'new')}"
                )
            return 0
        if args.source_command == "discover":
            exporter = ChatlogKeeper(project_root=PROJECT_ROOT)
            if not exporter.available:
                print("没有找到 chatlog-keeper。", file=sys.stderr)
                return 2
            try:
                payload = exporter.discover(args.source)
            except ExporterError as exc:
                print(f"discover 失败：{exc}", file=sys.stderr)
                return 3
            accounts = payload.get("accounts") or []
            conversations = payload.get("conversations") or []
            if not payload.get("available"):
                print("导出器没有返回可用会话；通常是尚未取钥，或客户端未登录。")
                print("提示：先在终端完成 chatlog-keeper 的取钥（按 README 的一次性步骤），再重试。")
            print(f"source={payload.get('source')} available={payload.get('available')} accounts={len(accounts)} conversations={len(conversations)}")
            for a in accounts:
                print(f"账号: {a.get('label')}  account_id={a.get('account_id')}  会话数={a.get('conversation_count')}")
            groups = [c for c in conversations if c.get("conversation_type") == "group"]
            groups.sort(key=lambda c: (-int(c.get("message_count") or 0), str(c.get("label") or "")))
            for c in groups[:80]:
                print(
                    f"[group] {c.get('label')} | account_id={c.get('account_id')} | "
                    f"conversation_id={c.get('conversation_id')} | messages={c.get('message_count')}"
                )
            if len(groups) > 80:
                print(f"...还有 {len(groups) - 80} 个群未显示")
            return 0
        if args.source_command == "add":
            source_id = store.add_source(
                source=args.source,
                account_id=args.account_id,
                conversation_id=args.conversation_id,
                conversation_name=args.name,
                conversation_type=args.conversation_type,
            )
            print(f"已添加/更新来源 #{source_id}：{args.name}")
            return 0
        if args.source_command == "add-visual":
            try:
                account, room, label = visual_group_row(args.name)
            except ValueError as exc:
                print(f"群名无效：{exc}", file=sys.stderr)
                return 2
            source_id = store.add_source(
                source="wechat",
                account_id=account,
                conversation_id=room,
                conversation_name=label,
                enabled=True,
            )
            print(f"已添加/更新微信视觉来源 #{source_id}：{label}")
            print("不会立即读取微信；请在下一次登录或手动「立即同步」时执行。")
            return 0
        if args.source_command == "remove":
            removed = store.remove_source(args.id)
            print(f"来源 #{args.id} 已删除。" if removed else f"来源 #{args.id} 不存在。")
            return 0 if removed else 2
        if args.source_command in {"enable", "disable"}:
            changed = store.set_source_enabled(args.id, args.source_command == "enable")
            print(f"来源 #{args.id} 已{'启用' if args.source_command == 'enable' else '停用'}。")
            return 0 if changed else 2
    finally:
        store.close()
    return 0


def _cmd_autostart(args: argparse.Namespace) -> int:
    _load_environment()
    if args.action == "status":
        info = autostart_mod.autostart_info()
        print(f"installed={info.get('installed')} task={info.get('task_name')} state={info.get('state')}")
        if info.get("detail"):
            print(info["detail"])
        return 0
    if args.action == "enable":
        ok, message = autostart_mod.enable_autostart(project_root=PROJECT_ROOT)
        print(message or ("已注册登录后自启动。" if ok else "注册失败。"))
        return 0 if ok else 2
    ok, message = autostart_mod.disable_autostart()
    print(message or ("已移除登录后自启动。" if ok else "移除失败。"))
    return 0 if ok else 2


def _cmd_open(_args: argparse.Namespace) -> int:
    _load_environment()
    port = _port_from_env()
    url = f"http://{DEFAULT_HOST}:{port}/"
    print(f"打开 {url}")
    webbrowser.open(url)
    return 0


def _cmd_key(args: argparse.Namespace) -> int:
    _load_environment()
    exporter = ChatlogKeeper(project_root=PROJECT_ROOT)
    if not exporter.available:
        print("没有找到 chatlog-keeper。", file=sys.stderr)
        return 2
    if args.method != "passive":
        print(
            f"警告：{args.method} 可能在被动扫描失败后启动调试器/客户端，项目自己把 active 标为中高风险；"
            "请先阅读 README 并自行确认。",
            file=sys.stderr,
        )
    print(f"正在执行 chatlog-keeper extract-key --source {args.source} --method {args.method} …")
    try:
        code, stdout, stderr = exporter.extract_key(args.source, method=args.method)
    except ExporterError as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 2
    if stdout.strip():
        print(stdout.strip())
    if stderr.strip():
        print(stderr.strip(), file=sys.stderr)
    print(f"exit={code}")
    return 0 if code == 0 else 3


def main(argv: list[str] | None = None) -> int:
    # Load .env before build_parser: the daemon --port default reads the port
    # from the environment while the parser is constructed.
    _load_environment()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "daemon":
            try:
                return _cmd_daemon(args)
            except Exception as exc:
                LOG.error("daemon_exit type=%s",type(exc).__name__)
                raise
        if args.command == "sync-once":
            return _cmd_sync_once(args)
        if args.command == "sources":
            return _cmd_sources(args)
        if args.command == "autostart":
            return _cmd_autostart(args)
        if args.command == "open":
            return _cmd_open(args)
        if args.command == "key":
            return _cmd_key(args)
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except ProfileError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    return 0
