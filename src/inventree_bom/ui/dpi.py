"""Display scaling: make the process DPI aware, and pixel sizes that follow the display's scaling.

Without DPI awareness Windows draws the whole window at 96 dpi and stretches the bitmap (blurry text at 125 %,
150 %, ...). KiCad starts the plugin as ``pythonw.exe bom_action.py``; that interpreter has no DPI-aware
manifest, so the process has to declare it itself, before the first window exists
(:func:`enable_dpi_awareness`, called first thing in the entry script). wxPython 4.2+ then lays out in
device pixels per monitor.
"""

from __future__ import annotations

import sys

_scale: float | None = None

# SetProcessDpiAwarenessContext handle values (windef.h): DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 is -4.
_PER_MONITOR_AWARE_V2 = -4


def enable_dpi_awareness() -> str:
    """Declare this process per-monitor DPI aware (Windows only); returns the API that worked, or ``""``.

    Tries PER_MONITOR_AWARE_V2 (Windows 10 1703+), then ``shcore.SetProcessDpiAwareness(2)`` (8.1+), then
    ``user32.SetProcessDPIAware`` (system aware, Vista+). A no-op on other systems; never raises (an
    already-set awareness, e.g. from a manifest, just makes the call fail harmlessly). Must run before wx
    creates a window.
    """
    if sys.platform != "win32":
        return ""
    try:
        import ctypes

        try:
            if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(_PER_MONITOR_AWARE_V2)):
                return "SetProcessDpiAwarenessContext"
        except (AttributeError, OSError):
            pass
        try:
            if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:  # S_OK; 2 = PROCESS_PER_MONITOR_DPI_AWARE
                return "SetProcessDpiAwareness"
        except (AttributeError, OSError):
            pass
        try:
            if ctypes.windll.user32.SetProcessDPIAware():
                return "SetProcessDPIAware"
        except (AttributeError, OSError):
            pass
    except Exception:  # noqa: BLE001 - scaling must never keep the plugin from starting
        pass
    return ""


def scale() -> float:
    """Scaling factor of the primary display (1.0 at 96 dpi), looked up once after the wx.App exists."""
    global _scale
    if _scale is None:
        import wx

        try:
            _scale = max(1.0, wx.Display(0).GetPPI().x / 96.0)
        except Exception:  # noqa: BLE001 - no display information: assume 96 dpi
            _scale = 1.0
    return _scale


def px(n: int) -> int:
    """``n`` device-independent pixels in device pixels (primary display's scaling)."""
    return round(n * scale())


def clamp_to_display(size, pos=None):
    """``size`` (a wx.Size) limited to the client area of the display at ``pos`` (primary display if None).

    Keeps a window that was sized for a large screen, or that grew with the scaling, fully on the screen.
    """
    import wx

    index = wx.NOT_FOUND
    if pos is not None and pos != wx.DefaultPosition:
        index = wx.Display.GetFromPoint(pos)
    area = wx.Display(index if index != wx.NOT_FOUND else 0).GetClientArea()
    return wx.Size(min(size.width, area.width), min(size.height, area.height))
