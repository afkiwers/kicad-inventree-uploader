"""Tests for the background Runner (callbacks delivered through an injected call_after)."""

from __future__ import annotations

import threading
import time

from inventree_bom.ui.worker import Runner


def wait_for(cond, timeout=5.0):
    """Poll until ``cond()`` is true."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def test_done_and_error_callbacks():
    queue, got = [], {}
    r = Runner(call_after=lambda fn, *a: queue.append((fn, a)))
    r.run(lambda: 41 + 1, lambda v: got.setdefault("ok", v))
    r.run(lambda: 1 / 0, None, lambda e: got.setdefault("err", type(e).__name__))
    assert wait_for(lambda: len(queue) == 2)
    for fn, a in queue:
        fn(*a)
    assert got == {"ok": 42, "err": "ZeroDivisionError"}
    r.close()


def test_nothing_delivered_after_close():
    queue = []
    gate = threading.Event()
    r = Runner(call_after=lambda fn, *a: queue.append((fn, a)))
    r.run(lambda: gate.wait(5), lambda v: queue.append("late"))
    r.close()
    gate.set()
    assert wait_for(lambda: r.running == 0)
    assert queue == []
    r.run(lambda: 1, lambda v: queue.append("never"))  # ignored once closed
    time.sleep(0.05)
    assert queue == []


def test_callback_exception_goes_to_on_unexpected():
    seen = []
    queue = []
    r = Runner(on_unexpected=seen.append, call_after=lambda fn, *a: queue.append((fn, a)))

    def bad(_v):
        raise ValueError("bug in a callback")

    r.run(lambda: 1, bad)
    assert wait_for(lambda: queue)
    for fn, a in queue:
        fn(*a)
    assert len(seen) == 1 and isinstance(seen[0], ValueError)
    r.close()


def test_critical_jobs_are_counted_until_they_finish():
    gate = threading.Event()
    r = Runner(call_after=lambda fn, *a: None)
    r.run(lambda: gate.wait(5), critical=True)
    r.run(lambda: gate.wait(5))
    assert wait_for(lambda: r.running == 2)
    assert r.critical_running == 1  # the exit code must wait for this one, not for the other
    gate.set()
    assert wait_for(lambda: r.running == 0 and r.critical_running == 0)
    r.close()
