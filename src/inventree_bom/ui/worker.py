"""Background execution for the plugin window: slow work (KiCad, network, keyring) stays off the GUI thread.

``Runner.run(fn, on_done, on_error)`` executes ``fn`` on a pool thread and delivers the outcome on the GUI
thread with ``wx.CallAfter``. After :meth:`Runner.close` (the window is closing) nothing is delivered
any more, so a callback can never touch a destroyed window.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

log = logging.getLogger("inventree_bom.ui")


class Runner:
    """Small thread pool with GUI-thread callbacks.

    ``on_unexpected`` is called (on the GUI thread) when a callback itself raises, so a bug shows up in the
    window's banner instead of killing the event loop.
    """

    def __init__(
        self,
        max_workers: int = 4,
        on_unexpected: Callable[[BaseException], None] | None = None,
        call_after: Callable[..., Any] | None = None,
    ) -> None:
        """Create the pool; ``call_after`` defaults to ``wx.CallAfter`` (tests may pass their own)."""
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="inventree-bom")
        self._on_unexpected = on_unexpected
        self._call_after = call_after
        self._closed = False
        self._lock = threading.Lock()
        self._running = 0
        self._critical = 0

    @property
    def closed(self) -> bool:
        """True after :meth:`close`: the window is gone and no callback will run."""
        return self._closed

    @property
    def running(self) -> int:
        """Number of jobs that have not finished yet (used to decide how to exit the process)."""
        with self._lock:
            return self._running

    @property
    def critical_running(self) -> int:
        """Number of running jobs that write to a server: the process must never be killed under them."""
        with self._lock:
            return self._critical

    def run(
        self,
        fn: Callable[[], Any],
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        critical: bool = False,
    ) -> None:
        """Run ``fn()`` on a worker; deliver ``on_done(result)`` or ``on_error(exc)`` on the GUI thread.

        ``critical`` marks a job that must be allowed to finish (an upload): see :attr:`critical_running`.
        """
        if self._closed:
            return
        with self._lock:
            self._running += 1
            self._critical += 1 if critical else 0

        def job() -> None:
            """Worker-thread body: run, then hand the outcome to the GUI thread."""
            try:
                try:
                    result = fn()
                except BaseException as exc:  # noqa: BLE001 - every failure must reach the user
                    log.debug("worker job failed: %r", exc)
                    self._deliver(on_error, exc, is_error=True)
                else:
                    self._deliver(on_done, result)
            finally:
                with self._lock:
                    self._running -= 1
                    self._critical -= 1 if critical else 0

        try:
            self._pool.submit(job)
        except RuntimeError:  # pool already shut down
            with self._lock:
                self._running -= 1
                self._critical -= 1 if critical else 0

    def post(self, fn: Callable[..., None], *args: Any) -> None:
        """Run ``fn(*args)`` on the GUI thread (callable from any thread; dropped once closed)."""
        self._deliver(lambda _a: fn(*args), None)

    def _deliver(self, cb: Callable[[Any], None] | None, arg: Any, is_error: bool = False) -> None:
        """Queue ``cb(arg)`` for the GUI thread (an error without a handler goes to ``on_unexpected``)."""
        if self._closed:
            return
        if cb is None:
            if not is_error:
                return
            cb = self._unexpected
        call_after = self._call_after
        if call_after is None:
            import wx  # imported lazily so this module can be imported without a display

            call_after = wx.CallAfter
        try:
            call_after(self._invoke, cb, arg)
        except Exception:  # noqa: BLE001 - the app may already be gone
            log.debug("could not queue a callback", exc_info=True)

    def _invoke(self, cb: Callable[[Any], None], arg: Any) -> None:
        """GUI-thread: run the callback unless the window closed meanwhile; contain its exceptions."""
        if self._closed:
            return
        try:
            cb(arg)
        except Exception as exc:  # noqa: BLE001 - a bug in a callback must not kill the event loop
            log.exception("error in a UI callback")
            self._unexpected(exc)

    def _unexpected(self, exc: BaseException) -> None:
        """Report an exception nobody handled."""
        if self._on_unexpected is not None and not self._closed:
            try:
                self._on_unexpected(exc)
            except Exception:  # noqa: BLE001
                log.exception("error while reporting an error")

    def close(self) -> None:
        """Stop delivering callbacks and drop queued jobs (running ones finish in the background)."""
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
