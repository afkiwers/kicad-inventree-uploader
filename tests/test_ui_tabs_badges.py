"""The coloured tab book and the badges of the target-assembly header."""

from __future__ import annotations

import pytest

from test_ui_smoke import app, cfg, make_frame, pump  # noqa: F401 - the app and the token fixtures

wx = pytest.importorskip("wx")


def click(badge) -> None:
    """Press a badge with the mouse (down, then up inside it)."""
    pos = wx.Point(badge.GetSize().width // 2, badge.GetSize().height // 2)
    for kind in (wx.wxEVT_LEFT_DOWN, wx.wxEVT_LEFT_UP):
        evt = wx.MouseEvent(kind)
        evt.SetEventObject(badge)
        evt.SetPosition(pos)
        badge.GetEventHandler().ProcessEvent(evt)


def press_key(badge, code: int) -> None:
    """Press and release a key on a badge."""
    for kind in (wx.wxEVT_KEY_DOWN, wx.wxEVT_KEY_UP):
        evt = wx.KeyEvent(kind)
        evt.SetEventObject(badge)
        evt.SetKeyCode(code)
        badge.GetEventHandler().ProcessEvent(evt)


def test_tab_colours_are_pastel_distinct_and_the_selected_tab_is_marked(app):  # noqa: F811
    from inventree_bom.ui import tabbook as tb

    for bg in (wx.Colour("#f0f0f0"), wx.Colour("#202020")):
        pal = tb.palette_for(bg)
        assert pal.dark == (bg.Red() < 128)
        sel = tb.tab_colours(tb.HUE_BOM, True, False, pal)
        idle = tb.tab_colours(tb.HUE_BOM, False, False, pal)
        assert sel[2] == tb.HUE_BOM and idle[2] is None  # only the selected tab has the underline
        assert sel[0] != idle[0]  # a stronger tint when selected
        assert tb.tab_colours(tb.HUE_SETTINGS, False, False, pal)[0] != idle[0]  # a colour of its own
    assert tb.mix("#ffffff", "#000000", 0.5) == "#808080"


def test_tab_book_keeps_the_notebook_api(app):  # noqa: F811
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    book = frame.notebook
    assert book.GetPageCount() == 2
    assert [book.GetPageText(i) for i in range(2)] == ["BOM", "Settings"]
    assert book.hues[0] != book.hues[1]
    book.ChangeSelection(0)  # (an unconfigured window would start on Settings)
    assert book.GetSelection() == 0 and book.GetCurrentPage() is frame.bom_page
    changed = []
    book.Bind(wx.EVT_BOOKCTRL_PAGE_CHANGED, lambda e: changed.append(e.GetSelection()) or e.Skip())
    book.SetSelection(1)
    assert book.GetSelection() == 1 and book.GetCurrentPage() is frame.settings_page and changed == [1]
    book.ChangeSelection(0)  # no event
    assert book.GetSelection() == 0 and changed == [1]
    frame.Close()
    pump(seconds=0.1)


def test_tab_strip_click_keys_and_step(app):  # noqa: F811
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    book, strip = frame.notebook, frame.notebook.strip
    book.ChangeSelection(0)
    assert strip.IsShown() and strip.GetSize().height > 0
    (x0, w0), (x1, w1) = strip.tab_rects()
    assert x1 >= x0 + w0 and strip.hit(x1 + w1 // 2) == 1 and strip.hit(x0 + w0 // 2) == 0
    assert strip.hit(x1 + w1 + 500) is None
    click_evt = wx.MouseEvent(wx.wxEVT_LEFT_DOWN)
    click_evt.SetEventObject(strip)
    click_evt.SetX(x1 + w1 // 2)
    click_evt.SetY(10)
    strip.GetEventHandler().ProcessEvent(click_evt)
    assert book.GetSelection() == 1
    for code, expect in ((wx.WXK_LEFT, 0), (wx.WXK_RIGHT, 1), (wx.WXK_HOME, 0), (wx.WXK_END, 1)):
        key = wx.KeyEvent(wx.wxEVT_KEY_DOWN)
        key.SetEventObject(strip)
        key.SetKeyCode(code)
        strip.GetEventHandler().ProcessEvent(key)
        assert book.GetSelection() == expect
    book.step(1)  # round the ends
    assert book.GetSelection() == 0
    book.step(-1)
    assert book.GetSelection() == 1
    # the accelerators the frame sets (Ctrl+PgUp / PgDn, Ctrl+Tab) are in its table
    assert frame.GetAcceleratorTable().IsOk()
    frame.Close()
    pump(seconds=0.1)


def test_help_topic_follows_the_shown_tab(app, monkeypatch):  # noqa: F811
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    frame.notebook.ChangeSelection(0)
    calls = []
    monkeypatch.setattr(frame, "show_help", lambda topic, anchor="": calls.append(topic))
    frame.on_help()
    frame.notebook.step(1)
    frame.on_help()
    frame.notebook.SetSelection(0)
    frame.on_help()
    assert calls == ["workflow", "settings", "workflow"]
    frame.Close()
    pump(seconds=0.1)


def test_badges_replace_the_links_and_follow_the_target(app, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(wx, "LaunchDefaultBrowser", lambda url, *a: opened.append(url))
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    assert not hasattr(frame, "change_link") and not hasattr(frame, "open_link")
    # no target yet: the search is shown and the badges are not
    assert frame.search_box.IsShown() and not frame.change_badge.IsShown() and not frame.open_badge.IsShown()
    frame.set_target(frame.search_box._get_search_fn()("")[0])
    assert pump(lambda: frame.idle and frame.diff is not None)
    assert frame.change_badge.IsShown() and frame.open_badge.IsShown() and not frame.search_box.IsShown()
    # both sit in the caption row at the top left of the header, above the chosen assembly's title
    cap_y = frame.change_badge.GetPosition().y
    assert cap_y < frame.chosen.GetPosition().y
    assert frame.change_badge.GetPosition().x < frame.card.GetSize().width // 2
    assert frame.change_badge.GetPosition().x < frame.open_badge.GetPosition().x
    assert frame.change_badge.GetToolTipText() and frame.open_badge.GetToolTipText()
    assert frame.change_badge.AcceptsFocus() and frame.open_badge.AcceptsFocus()

    click(frame.open_badge)  # opens the assembly's page
    assert len(opened) == 1 and "22" in opened[0]
    press_key(frame.open_badge, wx.WXK_RETURN)  # the keyboard does the same
    assert len(opened) == 2

    click(frame.change_badge)  # shows the search again, the badges go
    assert frame.changing_target and frame.search_box.IsShown() and not frame.change_badge.IsShown()
    frame.end_change_target()
    assert frame.change_badge.IsShown()
    press_key(frame.change_badge, wx.WXK_SPACE)
    assert frame.changing_target
    frame.end_change_target()

    # a disabled badge (an upload runs) does not react
    frame.change_badge.Enable(False)
    click(frame.change_badge)
    assert not frame.changing_target and not frame.change_badge.IsEnabled()
    frame.Close()
    pump(seconds=0.1)


def test_badge_states_and_colours(app):  # noqa: F811
    from inventree_bom.ui import tabbook as tb

    pal = tb.palette_for(wx.Colour("#f3f5f8"))
    normal = tb.badge_fill_colours(tb.HUE_CHANGE, "normal", pal)
    assert (
        len(
            {
                normal,
                tb.badge_fill_colours(tb.HUE_CHANGE, "hover", pal),
                tb.badge_fill_colours(tb.HUE_CHANGE, "pressed", pal),
                tb.badge_fill_colours(tb.HUE_CHANGE, "disabled", pal),
            }
        )
        == 4
    )
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    badge = frame.change_badge
    badge._set(hover=True)
    assert badge._hover
    badge._set(hover=False)
    assert not badge._hover
    best = badge.GetBestSize()
    assert best.width > best.height > 0
    frame.Close()
    pump(seconds=0.1)


# -- the Help icon at the right end of the tab row ----------------------------------------------------------


def test_help_icon_sits_in_the_tab_row_and_no_top_bar_is_left(app):  # noqa: F811
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    frame.Layout()
    icon, strip = frame.help_btn, frame.notebook.strip
    assert not hasattr(frame, "top_bar")
    assert icon.GetParent() is strip.GetParent() is frame  # one row: same parent
    ir, sr = icon.GetRect(), strip.GetRect()
    assert sr.y == 0 and ir.y == 0, "the window starts directly with the tab row"
    assert ir.height == sr.height  # same band, so vertically aligned
    last_x, last_w = strip.tab_rects()[-1]
    assert ir.x >= sr.x + last_x + last_w, "right of the last tab"
    assert ir.x + ir.width == frame.GetClientSize().width  # at the window's right end
    assert frame.notebook.GetRect().y == sr.y + sr.height  # the pages start right under the row
    circle = icon.circle_rect()
    tab_mid = (strip.FromDIP(strip.TOP) + sr.height - strip.FromDIP(strip.BAR)) / 2
    assert abs(circle.y + circle.height / 2 - tab_mid) <= 1  # centred on the tabs
    frame.Close()
    pump(seconds=0.1)


def test_help_icon_is_a_named_focusable_tooltipped_button(app, monkeypatch):  # noqa: F811
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    icon = frame.help_btn
    assert icon.GetName() == "Help" and icon.AcceptsFocus()
    assert icon.GetToolTipText() == "Help (F1)"
    calls: list[str] = []
    monkeypatch.setattr(frame, "show_help", lambda topic, anchor="": calls.append(topic))
    click(icon)
    assert calls == ["workflow"]  # the BOM page
    frame.notebook.SetSelection(1)
    press_key(icon, wx.WXK_SPACE)
    press_key(icon, wx.WXK_RETURN)
    assert calls == ["workflow", "settings", "settings"]
    press_key(icon, wx.WXK_ESCAPE)  # other keys do nothing
    assert len(calls) == 3
    frame.Close()
    pump(seconds=0.1)
