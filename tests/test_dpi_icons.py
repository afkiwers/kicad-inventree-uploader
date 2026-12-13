"""DPI awareness (before wx), the window icon (repo and installed layouts), the scrolling Settings page."""

from __future__ import annotations

import ast
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from inventree_bom import settings as st
from inventree_bom.ui import dpi, icons

ROOT = Path(__file__).resolve().parents[1]


def test_awareness_is_set_before_wx_in_the_entry_script():
    """bom_action.py calls enable_dpi_awareness() before it imports the app (which imports wx)."""
    tree = ast.parse((ROOT / "plugin" / "bom_action.py").read_text(encoding="utf-8"))
    call_line = import_line = None
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            if getattr(node.value.func, "id", "") == "enable_dpi_awareness":
                call_line = node.lineno
        if isinstance(node, ast.ImportFrom) and node.module == "inventree_bom.ui.app":
            import_line = node.lineno
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
            assert not any(n.split(".")[0] == "wx" for n in names), "wx imported at module level"
    assert call_line is not None and import_line is not None and call_line < import_line


def test_importing_the_dpi_module_does_not_import_wx():
    """The awareness call needs only ctypes: importing ui.dpi (and calling it) must not load wx."""
    code = (
        "import sys; sys.path.insert(0, r'%s')\n"
        "from inventree_bom.ui.dpi import enable_dpi_awareness\n"
        "enable_dpi_awareness()\n"
        "assert 'wx' not in sys.modules\n" % (ROOT / "src")
    )
    subprocess.run([sys.executable, "-I", "-c", code], check=True)


def test_awareness_noop_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert dpi.enable_dpi_awareness() == ""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API")
def test_awareness_falls_back_and_never_raises(monkeypatch):
    """The newest API is tried first; failures fall through to the older ones, an exception never escapes."""
    import ctypes

    calls: list[str] = []

    class Fn:
        def __init__(self, name, result=0, error=None):
            self.name, self.result, self.error = name, result, error

        def __call__(self, *a):
            calls.append(self.name)
            if self.error:
                raise self.error
            return self.result

    class NS:
        pass

    user32, shcore = NS(), NS()
    user32.SetProcessDpiAwarenessContext = Fn("ctx", 0)  # refused
    shcore.SetProcessDpiAwareness = Fn("shcore", 5)  # E_ACCESSDENIED
    user32.SetProcessDPIAware = Fn("legacy", 1)
    windll = NS()
    windll.user32, windll.shcore = user32, shcore
    monkeypatch.setattr(ctypes, "windll", windll, raising=False)
    assert dpi.enable_dpi_awareness() == "SetProcessDPIAware"
    assert calls == ["ctx", "shcore", "legacy"]
    user32.SetProcessDpiAwarenessContext = Fn("ctx", 1)
    assert dpi.enable_dpi_awareness() == "SetProcessDpiAwarenessContext"
    user32.SetProcessDpiAwarenessContext = Fn("ctx", error=OSError("x"))
    shcore.SetProcessDpiAwareness = Fn("shcore", error=AttributeError("x"))
    user32.SetProcessDPIAware = Fn("legacy", error=OSError("x"))
    assert dpi.enable_dpi_awareness() == ""


def test_icons_found_in_the_repository():
    for dark in (False, True):
        files = icons.icon_files(dark)
        theme = "dark" if dark else "light"
        assert [f.name for f in files] == [f"upload-bom-{theme}-{n}.png" for n in (16, 24, 32, 48)]


def test_icons_found_in_the_installed_layout(tmp_path):
    """tools/install_plugin.py copies plugin/* and the package into one folder: icons sit beside it."""
    target = tmp_path / "inventree-bom"
    shutil.copytree(ROOT / "plugin", target, ignore=shutil.ignore_patterns("__pycache__"))
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(ROOT / "src" / "inventree_bom", target / "inventree_bom", ignore=ignore)
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from inventree_bom.ui import icons\n"
        "print(len(icons.icon_files(False)), icons.icon_files(False)[0].parent)\n"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-c", code, str(target)], check=True, capture_output=True, text=True
    ).stdout.split(" ", 1)
    assert out[0] == "4" and Path(out[1].strip()) == (target / "icons").resolve()


wx = pytest.importorskip("wx")


@pytest.fixture(scope="module")
def app():
    try:
        a = wx.App()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no display: {exc}")
    yield a


def test_icon_bundle_and_window_icon(app):
    bundle = icons.icon_bundle(dark=False)
    assert bundle.GetIconCount() == 4
    frame = wx.Frame(None)
    icons.set_window_icon(frame)
    assert frame.GetIcons().GetIconCount() == 4
    frame.Destroy()


def test_clamp_to_display(app):
    area = wx.Display(0).GetClientArea()
    size = dpi.clamp_to_display(wx.Size(area.width * 3, area.height * 3))
    assert size.width <= area.width and size.height <= area.height


def _panel(tmp_path, monkeypatch, height):
    from inventree_bom.ui.settings_panel import SettingsPanel
    from inventree_bom.ui.worker import Runner

    monkeypatch.setenv(st.CONFIG_DIR_ENV, str(tmp_path / "cfg"))
    frame = wx.Frame(None, size=(800, height))
    settings = st.Settings(server_url="http://127.0.0.1:1")
    panel = SettingsPanel(frame, Runner(), lambda: settings, lambda *a: None)
    sizer = wx.BoxSizer(wx.VERTICAL)
    sizer.Add(panel, 1, wx.EXPAND)
    frame.SetSizer(sizer)
    frame.Show()
    frame.Layout()
    return frame, panel


def test_settings_save_bar_stays_reachable_in_a_small_window(app, tmp_path, monkeypatch):
    """With a window far too short for the form, the form scrolls and Save settings stays in view."""
    frame, panel = _panel(tmp_path, monkeypatch, 260)
    client_h = frame.GetClientSize().height
    pos = panel.save_btn.GetPosition() + panel.bar.GetPosition()
    assert 0 <= pos.y and pos.y + panel.save_btn.GetSize().height <= client_h
    virtual = panel._sc.GetVirtualSize().height
    assert virtual > panel._sc.GetClientSize().height  # the form is taller than its viewport: it scrolls
    frame.Destroy()


def test_token_status_for_unsaved_text(app, tmp_path, monkeypatch):
    frame, panel = _panel(tmp_path, monkeypatch, 800)
    panel._show_token_kind(None)
    assert panel.token_status.GetLabel() == "Token: not set"
    panel.token.SetValue("abc")
    assert panel.token_status.GetLabel().startswith("Token: not saved yet")
    panel.token.SetValue("")
    assert panel.token_status.GetLabel() == "Token: not set"
    panel._show_token_kind("keyring")
    assert "stored in" in panel.token_status.GetLabel()
    panel.token.SetValue("new")
    assert "not saved yet" in panel.token_status.GetLabel()
    frame.Destroy()
