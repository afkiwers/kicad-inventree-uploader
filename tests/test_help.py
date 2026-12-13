"""The help: its page parses into sections, and every link and (i) button leads to an anchor that exists.

The help window opens, shows a topic and closes in both modes, and its links never navigate it away.
"""

from __future__ import annotations

import re
import shutil
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from inventree_bom import settings as st
from inventree_bom.inventree_api import MIN_API_VERSION
from test_ui_smoke import app, cfg, make_frame, pump  # noqa: F401  (fixtures: a wx.App, a private config folder)

wx = pytest.importorskip("wx")

from inventree_bom.ui import help as help_mod  # noqa: E402  (needs wx)
from inventree_bom.ui import viewmodel as vm  # noqa: E402
from inventree_bom.ui.dialogs import ConfirmOverwriteDialog  # noqa: E402
from inventree_bom.ui.main_frame import ROW_COLOURS  # noqa: E402
from inventree_bom.ui.widgets import INFO_NAME  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HTML = help_mod.PAGE.read_text(encoding="utf-8")

# What each (i) button of the Settings page opens (label of the setting -> (topic, anchor)).
SETTINGS_INFO = {
    ("security", "security-http"),
    ("security", "security-token"),
    ("ids", "ids-autodetect"),
    ("unmatched", "unmatched-link"),
    ("skipped", "skipped-dnp"),
    ("grouping", "grouping-compress"),
    ("report", "report-validate"),
    ("security", "security-tls"),
}


# -- the page itself (no wx window) ----------------------------------------------------------------------


def test_sections_parse_and_match_the_topics():
    intro, found = help_mod.sections()
    assert [a for a, _t, _b in found] == list(help_mod.TOPICS)
    assert intro and "F1" in intro
    for anchor, title, body in found:
        assert title.strip() and len(body) > 200, anchor
    assert not re.search(r"@[A-Z]+@", help_mod.modern_page(False)), "a placeholder was left in the page"


def test_every_sidebar_group_names_real_sections():
    named = [a for _g, ids in help_mod.GROUPS for a in ids]
    assert sorted(named) == sorted(help_mod.TOPICS)  # every section is in the sidebar, exactly once


def test_anchors_are_unique_and_links_resolve():
    names = re.findall(r'<a name="([^"]+)"', HTML)
    assert len(names) == len(set(names)), "duplicate anchor"
    sub = set(names) - set(help_mod.TOPICS) - {"top"}
    assert all(help_mod.ANCHOR.fullmatch(a) for a in sub), "an anchor the window would refuse to jump to"
    hrefs = re.findall(r'href="([^"]*)"', HTML)
    assert hrefs
    for href in hrefs:
        assert href.startswith("#"), f"help links stay within the page: {href}"
        assert href[1:] in names, f"link to a missing anchor: {href}"


def test_modern_page_has_a_card_per_section_and_ids_on_headings():
    for dark in (False, True):
        page = help_mod.modern_page(dark)
        for topic in help_mod.TOPICS:
            assert f'<section id="{topic}">' in page
            assert f'<a href="#{topic}">' in page  # the sidebar
        assert '<h4 id="ids-autodetect">' in page and '<h4 id="existing-keep">' in page
        assert '<a name="' not in page  # wx's anchors are ids for the browser engine
    assert help_mod.LIGHT.bg in help_mod.modern_page(False) and help_mod.DARK.bg in help_mod.modern_page(True)
    assert help_mod.DARK.bg not in help_mod.modern_page(False)


def test_theme_follows_the_override(monkeypatch):
    monkeypatch.setenv(help_mod.THEME_ENV, "dark")
    assert help_mod.palette() is help_mod.DARK
    monkeypatch.setenv(help_mod.THEME_ENV, "light")
    assert help_mod.palette() is help_mod.LIGHT
    assert help_mod.palette(True) is help_mod.DARK  # an explicit choice wins


def test_classic_page_uses_the_palette_for_the_body():
    text = help_mod.page(True)
    assert f'bgcolor="{help_mod.DARK.bg}"' in text and f'link="{help_mod.DARK.accent}"' in text
    assert "@BG@" not in text and "@WARN@" not in text


def test_status_colours_in_the_help_are_those_of_the_table():
    """The colour table of the help shows the tints the table really uses."""
    for status, (bg, fg) in ROW_COLOURS.items():
        assert bg.upper() in HTML.upper() and fg.upper() in HTML.upper(), status
    for status in vm.RowStatus:
        assert status.value in HTML, f"the status {status.value!r} is not explained"


def test_what_the_help_states_matches_the_code():
    assert st.CONFIG_DIR_ENV in HTML
    assert f"API {MIN_API_VERSION}" in HTML
    assert "plugin.log" in HTML
    s = st.Settings()
    assert f"<code>{s.id_field}</code>" in HTML  # the default ID field
    assert f"<td valign='top'>{s.timeout_s:g}</td>" in HTML  # the default timeout
    assert st.SERVICE_NAME in HTML and st.TOKEN_FILE in HTML and st.SETTINGS_FILE in HTML
    for col in vm.COLUMNS:
        assert f"<b>{col}</b>" in HTML, col


def test_topic_of_maps_the_pages():
    assert help_mod.topic_of("BOM") == "workflow"
    assert help_mod.topic_of("Settings") == "settings"
    assert help_mod.topic_of("something else") == "start"
    assert help_mod.topic_of("") == "start"
    assert set(help_mod.TAB_TOPICS.values()) <= set(help_mod.TOPICS)


def test_target_accepts_topics_and_anchors_only():
    t = help_mod.HelpWindow._target
    assert t("ids") == "ids" and t("ids", "ids-autodetect") == "ids-autodetect"
    assert t("nonsense") == "top" and t("ids", 'x"); alert(1); ("') == "ids"  # no script can get through
    assert t("ids", "Ids-Autodetect") == "ids"


def test_help_files_ship_with_the_package_and_the_installer():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "*.html" in meta["tool"]["setuptools"]["package-data"]["inventree_bom.ui"]
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import install_plugin
    finally:
        sys.path.remove(str(ROOT / "tools"))
    # what install_plugin copies: the package tree with its ignore patterns, here into a scratch folder
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "inventree_bom"
        shutil.copytree(ROOT / "src" / "inventree_bom", dest, ignore=install_plugin.IGNORE)
        assert (dest / "ui" / "help.html").is_file() and (dest / "ui" / "help_shell.html").is_file()


# -- the windows -----------------------------------------------------------------------------------------


@pytest.fixture
def holder(app):  # noqa: F811
    """A frame to be the help's parent."""
    frame = wx.Frame(None)
    yield frame
    frame.Destroy()
    pump(seconds=0.05)


def info_buttons(win: wx.Window) -> list[wx.BitmapButton]:
    """Every (i) button below ``win``."""
    found = []
    for child in win.GetChildren():
        if isinstance(child, wx.BitmapButton) and child.GetName() == INFO_NAME:
            found.append(child)
        found += info_buttons(child)
    return found


def press(button: wx.Window) -> None:
    """Click a button (its handler runs at once)."""
    button.ProcessEvent(wx.CommandEvent(wx.wxEVT_BUTTON, button.GetId()))


def test_classic_window_opens_shows_a_topic_and_closes(holder, monkeypatch):
    monkeypatch.setenv(help_mod.CLASSIC_ENV, "1")
    win = help_mod.HelpWindow(holder, "ids", "ids-autodetect", dark=True)
    pump(seconds=0.2)
    assert win.view is None and win.html is not None and win.IsShown()
    assert "InvenTree ID" in win.text() and "How the InvenTree ID of a part is resolved" in win.text()
    win.show("table")  # reused for another topic
    win.show("no such topic")
    pump(seconds=0.2)
    win.Close()
    pump(seconds=0.2)
    assert not win  # destroyed


def test_classic_links_stay_in_the_page_or_go_to_the_browser(holder, monkeypatch):
    monkeypatch.setenv(help_mod.CLASSIC_ENV, "1")
    opened = []
    monkeypatch.setattr(wx, "LaunchDefaultBrowser", lambda url, *a: opened.append(url))
    win = help_mod.HelpWindow(holder, "start")
    jumps = []
    monkeypatch.setattr(win.html, "ScrollToAnchor", lambda a: jumps.append(a) or True)

    def click(href):
        win._on_link(SimpleNamespace(GetLinkInfo=lambda: SimpleNamespace(GetHref=lambda: href)))

    click("#existing-keep")
    assert jumps == ["existing-keep"] and opened == []
    click("https://inventree.example.com/docs")
    assert opened == ["https://inventree.example.com/docs"]
    win.Close()
    pump(seconds=0.1)


def wait_loaded(win: help_mod.HelpWindow) -> bool:
    """True when the browser engine has the page; False when it never started (the window fell back)."""
    pump(lambda: win._loaded or win.view is None, timeout=25)
    return win.view is not None and win._loaded


@pytest.mark.skipif(help_mod._webview_backend() is None, reason="no browser engine (wx.html2) here")
def test_modern_window_opens_shows_a_topic_and_closes(holder):
    win = help_mod.HelpWindow(holder, "existing", "existing-keep", dark=False)
    if not wait_loaded(win):
        win.Close()
        pytest.skip("the browser engine did not start here")
    assert win.html is None and win.IsShown() and win._watch is None  # loaded: the start-up watch is over
    assert "Getting started" in win.text() and "add and update only" in win.text()
    win.show("table")
    win.show("settings", "settings")
    pump(seconds=0.5)
    win.Close()
    pump(seconds=0.3)
    assert not win


@pytest.mark.skipif(help_mod._webview_backend() is None, reason="no browser engine (wx.html2) here")
def test_modern_links_never_navigate_the_window_away(holder, monkeypatch):
    import wx.html2 as webview

    opened = []
    monkeypatch.setattr(wx, "LaunchDefaultBrowser", lambda url, *a: opened.append(url))
    win = help_mod.HelpWindow(holder, "start")
    if not wait_loaded(win):
        win.Close()
        pytest.skip("the browser engine did not start here")
    navigations = []
    win.view.Bind(webview.EVT_WEBVIEW_NAVIGATING, lambda e: (navigations.append(e.GetURL()), e.Skip()))
    before = win.view.GetCurrentURL()
    # an internal link (the sidebar's, and one inside a card) and an outside link, clicked in the page
    win.view.RunScriptAsync("document.querySelector('#nav a[href=\"#table\"]').click()")
    win.view.RunScriptAsync("document.querySelector('section a[href^=\"#\"]').click()")
    pump(seconds=0.8)
    assert navigations == [] and opened == []  # scrolled within the page only
    win.view.RunScriptAsync(
        "var a=document.createElement('a'); a.href='https://inventree.example.com/x'; "
        "document.body.appendChild(a); a.click();"
    )
    pump(lambda: bool(opened), timeout=10)
    assert opened == ["https://inventree.example.com/x"]  # the web browser, not this window
    assert win.view.GetCurrentURL() == before
    win.Close()
    pump(seconds=0.2)


@pytest.mark.skipif(help_mod._webview_backend() is None, reason="no browser engine (wx.html2) here")
def test_a_modern_window_without_its_page_falls_back_to_the_simple_view(holder):
    win = help_mod.HelpWindow(holder, "settings")
    assert win.view is not None and not win._loaded
    win._not_loaded()  # what the watch does when the page never comes
    assert win.view is None and win.html is not None and win._watch is None
    assert "Settings reference" in win.text()
    win.Close()
    pump(seconds=0.2)


@pytest.mark.skipif(help_mod._webview_backend() is None, reason="no browser engine (wx.html2) here")
@pytest.mark.parametrize("how", ["close", "destroy"])
def test_the_start_up_watch_stops_with_the_window(holder, how):
    win = help_mod.HelpWindow(holder, "start")
    watch = win._watch
    assert watch is not None and watch.IsRunning()
    # closed (the X) or destroyed (the parent goes) before the engine reported the page
    win.Close() if how == "close" else win.Destroy()
    pump(seconds=0.3)
    assert win._watch is None and not watch.IsRunning()


# -- Help button, F1 and the (i) buttons of the plugin window --------------------------------------------


def recorded_help(frame, monkeypatch) -> list[tuple[str, str]]:
    """Replace the frame's help opener by one that records (topic, anchor)."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(frame, "show_help", lambda topic, anchor="": calls.append((topic, anchor)))
    return calls


def test_help_button_and_f1_open_the_help_of_the_page_shown(app, monkeypatch):  # noqa: F811
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    calls = recorded_help(frame, monkeypatch)
    assert frame.help_btn.GetLabel() == "Help" and frame.GetAcceleratorTable().IsOk()
    press(frame.help_btn)
    assert calls == [("workflow", "")]  # the BOM page
    frame.notebook.SetSelection(1)
    frame.ProcessEvent(wx.CommandEvent(wx.wxEVT_MENU, frame._help_id))  # what F1 sends
    assert calls[-1] == ("settings", "")
    frame.Close()
    pump(seconds=0.1)


def test_one_help_window_is_reused_and_raised(app, monkeypatch):  # noqa: F811
    monkeypatch.setenv(help_mod.CLASSIC_ENV, "1")
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    frame.on_help()
    first = frame._help
    assert first and first.IsShown() and first.IsEnabled()
    frame.show_help("security", "security-tls")
    assert frame._help is first  # the same window
    first.Close()
    pump(seconds=0.2)
    frame.show_help("ids")
    assert frame._help and frame._help is not first and frame._help.IsShown()  # a closed one is replaced
    frame.Close()
    pump(seconds=0.2)


def test_every_info_button_opens_an_anchor_that_exists(app, monkeypatch):  # noqa: F811
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    calls = recorded_help(frame, monkeypatch)
    buttons = info_buttons(frame.settings_page)
    assert {b.help_target for b in buttons} == SETTINGS_INFO
    defined = help_mod.anchors()
    for b in buttons:
        topic, anchor = b.help_target
        assert topic in help_mod.TOPICS and anchor in defined, (topic, anchor)
        assert anchor.startswith(topic + "-")  # the paragraph lies in the section that is named
        assert b.GetToolTipText().endswith("(click: opens the help)")
        press(b)
    assert sorted(calls) == sorted(SETTINGS_INFO)
    frame.Close()
    pump(seconds=0.1)


def test_confirm_dialog_info_button_opens_the_keep_existing_help(app, monkeypatch):  # noqa: F811
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    calls = recorded_help(frame, monkeypatch)
    plans = {False: vm.ConfirmPlan("a", ["- x"]), True: vm.ConfirmPlan("b", ["= kept: x"])}
    dlg = ConfirmOverwriteDialog(frame, "PCBA", plans, show_keep=True, keep_default=True)
    try:
        (button,) = info_buttons(dlg)
        assert button.help_target == ("existing", "existing-keep")
        assert button.help_target[1] in help_mod.anchors()
        press(button)  # the dialog's parent shows the help
        assert calls == [("existing", "existing-keep")]
    finally:
        dlg.Destroy()
    plain = ConfirmOverwriteDialog(frame, "PCBA", plans, show_keep=False)  # no checkbox, no (i)
    try:
        assert info_buttons(plain) == []
    finally:
        plain.Destroy()
    frame.Close()
    pump(seconds=0.1)
