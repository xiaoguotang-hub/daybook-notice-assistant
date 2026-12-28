"""Run the bundled M1a acceptance sample: ``python -m notice_app.planner``."""
from __future__ import annotations

import json

from .acceptance import run_acceptance

report = run_acceptance()
print(json.dumps(report, ensure_ascii=False, indent=2))
raise SystemExit(0 if report["ok"] else 1)
