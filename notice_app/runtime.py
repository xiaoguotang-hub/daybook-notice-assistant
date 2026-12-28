"""Small thread-safe runtime status shared by daemon and HTTP API."""
from __future__ import annotations

import copy
import threading
from typing import Any


class RuntimeState:
    def __init__(self, **initial: Any):
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {
            "phase": "starting",
            "syncing": False,
            "worker_running": False,
            "started_at": None,
            "last_cycle_started_at": None,
            "last_cycle_finished_at": None,
            "qq_logon_warning": None,
            "last_error": None,
            "last_summaries": [],
            "exporter": {"available": False, "mode": "missing"},
            "visual_stop_requested": False,
            "visual_progress": "",
            "port": None,
        }
        self._data.update(initial)

    def update(self, **values: Any) -> dict[str, Any]:
        with self._lock:
            self._data.update(values)
            return copy.deepcopy(self._data)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)
