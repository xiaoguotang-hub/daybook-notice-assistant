"""Local adapter for a single QQ receive process. Keep the upstream CLI unchanged."""
import sys
from pathlib import Path


def main():
    sys.path.insert(0, str(Path.cwd()))
    from chatlog_keeper import cli, receive, stream_protocol

    class QQWindow(receive._Window):
        def _record(self, row):
            if (self.scope["source"] == "qq" and isinstance(row, dict)
                    and row.get("decode_status") == "unreadable"):
                # Only the exporter's strictly validated recovery marker qualifies.
                # Keep upstream scope, timestamp, size, page and terminal checks.
                stream_protocol.validate_message_stream_record(row)
                row = dict(row, content="", notice_gap=True)
                del row["decode_status"]
            return super()._record(row)

    receive._Window = QQWindow
    return cli.main()


if __name__ == "__main__":
    raise SystemExit(main())
