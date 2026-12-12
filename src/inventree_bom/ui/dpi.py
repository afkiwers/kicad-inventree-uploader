"""Pixel sizes that follow the display's scaling (wx 4.2/4.3 on Windows lays out in device pixels)."""

from __future__ import annotations

_scale: float | None = None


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
    """``n`` device-independent pixels in device pixels."""
    return round(n * scale())
