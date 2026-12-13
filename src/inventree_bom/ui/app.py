"""Plugin entry point: logging, command line, the wx application and the main window."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import re
import sys

from .. import settings as st
from .dpi import enable_dpi_awareness

LOG_NAME = "plugin.log"


class RedactFilter(logging.Filter):
    """Blank out anything that looks like an API token or an Authorization header in a log record."""

    _PATTERNS = [
        (re.compile(r"(?i)(authorization['\"]?\s*[:=]\s*['\"]?)(token\s+)?[^\s'\",}]+"), r"\1***"),
        (re.compile(r"(?i)\btoken\s+[A-Za-z0-9_\-\.]{12,}"), "token ***"),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrite the formatted message (and drop its args) with the secrets replaced."""
        try:
            text = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not break logging
            return True
        for pattern, repl in self._PATTERNS:
            text = pattern.sub(repl, text)
        record.msg, record.args = text, None
        return True


def setup_logging() -> None:
    """Log to ``plugin.log`` in the settings folder (rotating, secrets redacted); never fail the plugin."""
    root = logging.getLogger("inventree_bom")
    if any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        return
    root.setLevel(logging.INFO)
    try:
        folder = st.settings_dir()
        folder.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            folder / LOG_NAME, maxBytes=512_000, backupCount=2, encoding="utf-8"
        )
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactFilter())
    root.addHandler(handler)
    # urllib3 / requests may include URLs and header names at DEBUG; keep them quiet.
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Command line: KiCad passes none; the dev options replace the KiCad connection."""
    ap = argparse.ArgumentParser(prog="bom_action")
    ap.add_argument("--parts-json", help="dev mode: read BoardPart dicts from this file instead of KiCad")
    ap.add_argument("--board-name", help="dev mode: board name for the title and the remembered assembly")
    args, _unknown = ap.parse_known_args(argv)
    return args


def _set_app_id() -> None:
    """Windows: give the process its own taskbar identity (so the taskbar shows the plugin's icon)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("io.github.afkiwers.inventree-bom")
    except Exception:  # noqa: BLE001 - cosmetic only
        pass


def plugin_main(argv: list[str]) -> int:
    """Run the plugin window until it is closed; ``argv`` are the arguments KiCad passed."""
    setup_logging()
    log = logging.getLogger("inventree_bom")
    args = parse_args(argv)
    enable_dpi_awareness()  # again (cheap): a caller other than bom_action.py may not have done it; before wx
    import wx  # imported here: the core must stay importable without wxPython

    from .main_frame import MainFrame, StartOptions

    _set_app_id()
    app = wx.App()
    frame = MainFrame(StartOptions(parts_json=args.parts_json, board_name=args.board_name))
    frame.Show()
    frame.start()
    log.info("window opened")
    app.MainLoop()
    log.info("window closed")
    runner = frame._runner
    pending, writing = runner.running, runner.critical_running
    del app
    if pending and not writing:
        # A read-only request (search, lookup) is still running on a worker thread (non-daemon): do not wait
        # for it to time out. Never do this while an upload runs: killing it half-way would leave a
        # half-written BOM, so Python waits for that worker to finish its step instead.
        logging.shutdown()
        os._exit(0)
    return 0


if __name__ == "__main__":
    sys.exit(plugin_main(sys.argv[1:]))
