"""PyInstaller entry point for the Windows Daybook executable.

Double-clicking (no arguments) opens the standalone DAYBOOK desktop window
(embedded WebView2, not the system browser). Command line subcommands such as
``daemon`` (used by the logon scheduled task) are forwarded unchanged.
"""
from __future__ import annotations

import sys

from notice_app.cli import main


if __name__ == "__main__":
    argv = sys.argv[1:]
    if not argv:
        from notice_app.desktop import run_desktop

        raise SystemExit(run_desktop())
    raise SystemExit(main(argv))
