"""Plugin window entry point (stub: milestone 1 only shows a message)."""

from __future__ import annotations


def plugin_main(argv: list[str]) -> int:
    """Run the plugin; ``argv`` are the command-line arguments KiCad passed. Returns the exit code."""
    import wx  # imported here: the core must stay importable without wxPython

    app = wx.App()
    wx.MessageBox("Upload BOM to InvenTree: not implemented yet.", "InvenTree BOM Uploader")
    del app
    return 0
