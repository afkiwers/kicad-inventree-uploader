"""The plugin's window icon: found in the repository and in the installed plugin folder."""

from __future__ import annotations

from pathlib import Path

SIZES = (16, 24, 32, 48)


def icon_dirs() -> list[Path]:
    """Folders that may hold ``upload-bom-<theme>-<size>.png``, best first.

    Installed: ``<plugin folder>/icons`` next to the ``inventree_bom`` package (tools/install_plugin.py copies
    ``plugin/*`` and the package into one folder). Repository: ``plugin/icons`` beside ``src``.
    """
    here = Path(__file__).resolve()
    return [here.parents[2] / "icons", here.parents[3] / "plugin" / "icons"]


def icon_files(dark: bool = False) -> list[Path]:
    """The existing PNG files of one theme, smallest first (empty when the icons are not there)."""
    theme = "dark" if dark else "light"
    for folder in icon_dirs():
        files = [folder / f"upload-bom-{theme}-{n}.png" for n in SIZES]
        found = [f for f in files if f.is_file()]
        if found:
            return found
    return []


def system_is_dark() -> bool:
    """Whether the system uses a dark appearance (False when wx cannot tell)."""
    try:
        import wx

        return bool(wx.SystemSettings.GetAppearance().IsDark())
    except Exception:  # noqa: BLE001 - older wx / no display: the light icon
        return False


def icon_bundle(dark: bool | None = None):
    """A ``wx.IconBundle`` of the plugin icon (``dark`` None: follows the system); empty without files."""
    import wx

    bundle = wx.IconBundle()
    for path in icon_files(system_is_dark() if dark is None else dark):
        image = wx.Image(str(path), wx.BITMAP_TYPE_PNG)
        if image.IsOk():
            bundle.AddIcon(wx.Icon(wx.Bitmap(image)))
    return bundle


def set_window_icon(window) -> None:
    """Put the plugin icon on a frame or dialog (title bar, taskbar, Alt+Tab); never raises."""
    try:
        bundle = icon_bundle()
        if bundle.GetIconCount():
            window.SetIcons(bundle)
    except Exception:  # noqa: BLE001 - a missing icon must not stop a window
        pass
