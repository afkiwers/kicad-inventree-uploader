"""Privacy checks for screenshots that have to be taken from the screen (popups, menus, tooltips).

A popup menu or a tooltip is a window of its own that ``PrintWindow`` of the main window does not contain, so
those states copy a screen rectangle. That rectangle must never show anything but this process's own windows
(a browser on the user's desktop may show private pages). The rules, enforced by ``window_shot.py``:

1. an opaque neutral backdrop frame of this process covers the whole grab area, behind the plugin window;
2. the backdrop and the plugin window are made topmost before the grab;
3. ``verify_private`` samples the rectangle on a grid with ``WindowFromPoint`` and refuses (``PrivacyError``)
   if any sample belongs to another process: then no file is written;
4. the picture is cropped to the plugin window plus its own popups, never more (``crop_rect``).

The functions here take the platform lookups as arguments, so they are testable without a desktop.
"""

from __future__ import annotations

import ctypes
import os
from collections.abc import Callable, Iterable

Rect = tuple[int, int, int, int]  # left, top, right, bottom in screen pixels (right / bottom exclusive)
SAMPLE_STEP = 20


class PrivacyError(RuntimeError):
    """A window of another process lies inside the rectangle that was to be grabbed."""


def union_rect(rects: Iterable[Rect]) -> Rect:
    """The smallest rectangle containing all ``rects`` (at least one)."""
    rs = list(rects)
    return (min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs))


def intersect_rect(a: Rect, b: Rect) -> Rect | None:
    """The overlap of two rectangles, or None when it is empty."""
    r = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return r if r[0] < r[2] and r[1] < r[3] else None


def crop_rect(main: Rect, own_windows: Iterable[Rect], extent: Rect) -> Rect:
    """The grab rectangle: the plugin window plus its own popups, clipped to the backdrop ``extent``.

    Nothing beyond what belongs to the plugin is included.
    """
    popups = [c for c in (intersect_rect(r, extent) for r in own_windows) if c is not None]
    return union_rect([main, *popups])


def sample_points(rect: Rect, step: int = SAMPLE_STEP) -> list[tuple[int, int]]:
    """A grid over ``rect`` every ``step`` pixels, always including the last row and column."""
    left, top, right, bottom = rect
    xs = sorted({*range(left, right, step), right - 1})
    ys = sorted({*range(top, bottom, step), bottom - 1})
    return [(x, y) for y in ys for x in xs]


def verify_private(
    rect: Rect,
    pid_at: Callable[[int, int], int | None],
    own_pid: int | None = None,
    step: int = SAMPLE_STEP,
) -> int:
    """Check that every sample point of ``rect`` belongs to this process; raise ``PrivacyError`` otherwise.

    ``pid_at(x, y)`` is the process id of the window at that screen point (None when there is none).
    Returns the number of points checked.
    """
    own = os.getpid() if own_pid is None else own_pid
    points = sample_points(rect, step)
    for x, y in points:
        pid = pid_at(x, y)
        if pid != own:
            raise PrivacyError(
                f"screenshot aborted, no file written: the point ({x}, {y}) of the grab area {rect} "
                f"belongs to another program (process {pid}); close or move it and run again"
            )
    return len(points)


# --- Windows lookups (not used by the tests) -------------------------------------------------------------


def pid_at_point(x: int, y: int) -> int | None:
    """The process id of the window under a screen point (``WindowFromPoint``), None if there is none."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    if not hwnd:
        return None
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def own_visible_windows(exclude: Iterable[int] = ()) -> list[Rect]:
    """Rectangles of this process's visible top-level windows (menu, tooltip), minus ``exclude`` handles."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    skip = set(exclude)
    found: list[Rect] = []
    me = os.getpid()
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd: int, _lparam: int) -> bool:
        """EnumWindows callback: keep our own visible windows."""
        if hwnd in skip or not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != me:
            return True
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        if r.right > r.left and r.bottom > r.top:
            found.append((r.left, r.top, r.right, r.bottom))
        return True

    user32.EnumWindows(proc(visit), 0)
    return found


def set_topmost(hwnd: int, on: bool) -> None:
    """Put a window at the top of the topmost band (or back to the normal band) without activating it."""
    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    after = ctypes.c_void_p(-1 if on else -2)  # HWND_TOPMOST / HWND_NOTOPMOST
    user32.SetWindowPos(hwnd, after, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # NOSIZE | NOMOVE | NOACTIVATE
