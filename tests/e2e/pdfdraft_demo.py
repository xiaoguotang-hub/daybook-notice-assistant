"""Isolated demo server for the planner PDF/draft browser E2E.

Uses a brand-new temporary SQLite database, a loopback-only ephemeral port
(never 8765) and a fake worker.  It never reads or writes the formal service
data.  Start it with ``tests/e2e/pdfdraft_ui_e2e.mjs`` or manually:

    PDFDRAFT_DEMO_PORT=8917 .venv/Scripts/python.exe -B -X utf8 \
        tests/e2e/pdfdraft_demo.py

It prints ``PDFDRAFT_DEMO_READY http://127.0.0.1:<port>`` once listening.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from notice_app.runtime import RuntimeState
from notice_app.server import AppContext, make_server
from notice_app.store import SHANGHAI, Store
from notice_parser.config import Settings
from tests.test_planner_api import FakeWorker


def main() -> None:
    port = int(os.environ.get("PDFDRAFT_DEMO_PORT", "8917"))
    if port == 8765:
        raise SystemExit("refusing formal port 8765")
    with tempfile.TemporaryDirectory(prefix="pdfdraft-demo-") as tmp:
        store = Store(Path(tmp) / "demo.sqlite3")
        ctx = AppContext(
            store=store,
            runtime=RuntimeState(worker_running=True, syncing=False, phase="manual"),
            settings=Settings(api_key="test", cache_enabled=False),
            worker=FakeWorker(),
            planner_now=datetime.now(SHANGHAI),
        )
        server = make_server(ctx, host="127.0.0.1", port=port)
        print(f"PDFDRAFT_DEMO_READY http://127.0.0.1:{port}", flush=True)
        try:
            server.serve_forever()
        finally:
            server.server_close()
            store.close()


if __name__ == "__main__":
    main()
