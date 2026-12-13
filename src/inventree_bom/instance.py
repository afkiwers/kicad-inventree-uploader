"""One plugin window per board: a lock file in the settings folder (PID + stale-lock detection).

Two windows for the same board would race each other's uploads. The lock is a small JSON file named after a
hash of the board key; it holds the PID of the owner. A lock whose process no longer exists (the window was
killed) is stale and is taken over. Different boards never block each other.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import settings as st

log = logging.getLogger("inventree_bom")


def pid_alive(pid: int) -> bool:
    """Return True when a process with this PID exists (Windows: OpenProcess; POSIX: signal 0)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        process_query_limited_information = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True  # cannot tell: assume it lives (never steal a lock by mistake)
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass
class InstanceLock:
    """A held lock; :meth:`release` removes the file (only when it is still ours)."""

    path: Path
    pid: int

    def release(self) -> None:
        """Delete the lock file if it still names this process."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("pid") != self.pid:
                return
            self.path.unlink()
        except (OSError, ValueError):
            pass


def lock_path(board_key: str) -> Path:
    """Lock file of a board (the key is hashed: it may be a long path)."""
    digest = hashlib.sha256(board_key.encode("utf-8")).hexdigest()[:16]
    return st.settings_dir() / f"open-{digest}.lock"


def acquire(board_key: str, pid: int | None = None) -> InstanceLock | int:
    """Take the lock for a board: an :class:`InstanceLock`, or the PID of the window that already holds it.

    A lock file of a dead process is replaced. The file is created exclusively, so two windows starting at
    the same moment cannot both win.
    """
    me = os.getpid() if pid is None else pid
    path = lock_path(board_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"pid": me, "board": board_label(board_key), "time": time.time()})
    for _attempt in range(3):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _holder(path)
            if holder is not None and pid_alive(holder):
                return holder
            log.info("taking over a stale lock %s", path.name)
            try:
                path.unlink()
            except OSError:
                pass
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        return InstanceLock(path, me)
    # Could not settle it (a file we cannot delete): do not block the user over a lock problem.
    log.warning("could not create the lock file %s; going on without it", path)
    return InstanceLock(path, me)


def board_label(board_key: str) -> str:
    """File name part of a board key (what the lock file records for humans)."""
    return os.path.basename(board_key) or board_key


def _holder(path: Path) -> int | None:
    """PID written in a lock file; None when it is unreadable (treated as stale)."""
    try:
        pid = json.loads(path.read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError):
        return None
    return pid if isinstance(pid, int) and not isinstance(pid, bool) else None
