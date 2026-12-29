"""PyInstaller entry point for the Windows Daybook executable.

Double-click with no arguments starts the normal daemon (including its sync
worker). Command line subcommands are still forwarded unchanged.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser

from notice_app.cli import main
from notice_app.paths import PROJECT_ROOT


if __name__ == "__main__":
    argv = sys.argv[1:]
    if not argv:
        # Double-click: run the normal daemon (worker included), then open the
        # local dashboard. Keep this console open; closing it stops the service.
        os.chdir(PROJECT_ROOT)
        argv = ["daemon"]
        from notice_app.cli import _load_environment
        _load_environment()
        port = os.environ.get("NOTICE_ASSISTANT_PORT", "8765")
        url = f"http://127.0.0.1:{port}/"
        # If the scheduled daemon is already running, double-clicking the exe
        # should just bring up the dashboard instead of fighting for the DB lock.
        try:
            import json as _json
            import urllib.request as _urllib_request
            with _urllib_request.urlopen(url + "api/health", timeout=1.0) as _response:
                _health = _json.load(_response)
            if isinstance(_health, dict) and _health.get("service") == "notice-assistant":
                print(f"DAYBOOK 已在运行，正在打开本地页面：{url}", flush=True)
                webbrowser.open(url)
                raise SystemExit(0)
        except SystemExit:
            raise
        except Exception:
            pass
        print(f"DAYBOOK 通知助手正在启动：{url}", flush=True)
        print("这是本地服务窗口；关闭窗口会停止同步。数据保存在本文件夹的 data/。", flush=True)
        threading.Thread(target=lambda: (time.sleep(2.5), webbrowser.open(url)), daemon=True).start()
    raise SystemExit(main(argv))
