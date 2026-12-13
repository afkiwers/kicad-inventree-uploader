"""Reusable wx widgets: wrapping text, the coloured status banner and the search-as-you-type part picker."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import wx
from wx.lib.wordwrap import wordwrap

from ..models import PartInfo
from . import colours
from .dpi import px
from .worker import Runner

log = logging.getLogger("inventree_bom.ui")

# Banner colours: (background, border, text). Light tints with dark text so they read on any system theme.
BANNER_COLOURS = colours.LIGHT.banners  # the light variant; the banner picks the current one (colours.py)
SEARCH_DEBOUNCE_MS = 250


def truncate(text: str, n: int) -> str:
    """Shorten ``text`` to ``n`` characters with an ellipsis."""
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def stretch_last_column(lst: wx.ListCtrl, min_width: int = 120) -> None:
    """Give the last column of a report list all the width the others leave free."""
    n = lst.GetColumnCount()
    used = sum(lst.GetColumnWidth(i) for i in range(n - 1))
    free = lst.GetClientSize().width - used
    lst.SetColumnWidth(n - 1, max(free, px(min_width)))


class WrappedText(wx.StaticText):
    """A static text that re-wraps itself to its width (wx wraps only once, at the width it is told)."""

    def __init__(self, parent: wx.Window, label: str = "", **kw: Any) -> None:
        """Create the text; the full unwrapped text is kept in ``_full``."""
        # No auto-resize: SetLabel must not resize the control (that fires EVT_SIZE and re-wraps without end).
        kw["style"] = kw.get("style", 0) | wx.ST_NO_AUTORESIZE
        super().__init__(parent, label=label, **kw)
        self._full = label
        self._wrap_w = -1
        self.Bind(wx.EVT_SIZE, self._on_size)

    def set_text(self, text: str) -> None:
        """Replace the text and wrap it to the current width."""
        self._full = text
        self._wrap_w = -1
        self._rewrap(self.GetSize().width)

    def _on_size(self, event: wx.SizeEvent) -> None:
        """Re-wrap when the width changed."""
        event.Skip()
        self._rewrap(event.GetSize().width)

    def _rewrap(self, width: int) -> None:
        """Wrap the text to ``width`` pixels and make the control exactly as tall as its lines.

        The wrapping is done here (``wx.lib.wordwrap``) and the height is set as minimum size, instead of
        trusting the control's best size, which wx does not always recompute after ``Wrap``.
        """
        if width <= 20:
            self.SetLabelText(self._full)
            return
        if width == self._wrap_w:
            return
        self._wrap_w = width
        dc = wx.ClientDC(self)
        dc.SetFont(self.GetFont())
        wrapped = wordwrap(self._full, width, dc)
        self.SetLabelText(wrapped)
        height = (wrapped.count("\n") + 1) * dc.GetCharHeight()
        self.SetMinSize((-1, height))
        wx.CallAfter(self._relayout)

    def _relayout(self) -> None:
        """Lay every ancestor out again after the wrapped height changed (ignored when destroyed).

        Inner to outer: each level must see the new height before the next one distributes the space.
        """
        if not self:
            return
        win = self.GetParent()
        while win:
            win.InvalidateBestSize()
            win.Layout()
            win.Refresh()
            if win.IsTopLevel():
                break
            win = win.GetParent()


class BannerPanel(wx.Panel):
    """Coloured strip with a message and optional action buttons; hidden while there is nothing to say."""

    def __init__(self, parent: wx.Window, on_action: Callable[[str], None]) -> None:
        """Build the strip; ``on_action(id)`` is called when a button is pressed."""
        super().__init__(parent)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)  # required by wx.AutoBufferedPaintDC
        self._on_action = on_action
        self._kind = "info"
        self._sizer = wx.BoxSizer(wx.HORIZONTAL)
        self._text = WrappedText(self, "")
        self._sizer.Add(self._text, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, px(10))
        self._buttons = wx.BoxSizer(wx.HORIZONTAL)
        self._sizer.Add(self._buttons, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, px(8))
        self.SetSizer(self._sizer)
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Hide()

    @property
    def text(self) -> str:
        """The message currently shown."""
        return self._text._full

    @property
    def kind(self) -> str:
        """The current kind (``info`` / ``warn`` / ``error`` / ``ok``)."""
        return self._kind

    def show_banner(self, kind: str, text: str, actions: tuple[str, ...] = ()) -> None:
        """Show ``text`` in the colours of ``kind`` with one button per action id."""
        bg, _border, fg = colours.palette().banners[kind]
        self._kind = kind
        self.SetBackgroundColour(bg)
        self._text.SetBackgroundColour(bg)
        self._text.SetForegroundColour(fg)
        self._text.set_text(text)
        labels = {
            "retry": "Retry",
            "settings": "Open settings",
            "refresh": "Refresh from board",
            "change": "Choose another assembly",
            "settings_back": "Back to Settings",
        }
        self._buttons.Clear(delete_windows=True)
        for act in actions:
            btn = wx.Button(self, label=labels.get(act, act))
            btn.Bind(wx.EVT_BUTTON, lambda _e, a=act: self._on_action(a))
            self._buttons.Add(btn, 0, wx.LEFT, px(6))
        self.Show()
        self.GetParent().Layout()
        self.Refresh()

    def clear(self) -> None:
        """Hide the banner."""
        if self.IsShown():
            self._text._full = ""
            self.Hide()
            self.GetParent().Layout()

    def _on_paint(self, _event: wx.PaintEvent) -> None:
        """Draw the background and a 1 px border in the kind's colour."""
        dc = wx.AutoBufferedPaintDC(self)
        bg, border, _fg = colours.palette().banners[self._kind]
        w, h = self.GetClientSize()
        dc.SetBackground(wx.Brush(bg))
        dc.Clear()
        dc.SetPen(wx.Pen(border))
        dc.SetBrush(wx.TRANSPARENT_BRUSH)
        dc.DrawRectangle(0, 0, w, h)


class PartSearchBox(wx.Panel):
    """Search-as-you-type picker for InvenTree parts.

    A search field with a result list right under it. Typing starts a search after a 250 ms pause on a worker
    thread; answers of older searches are dropped (generation counter). Up / Down move in the list, Enter
    picks,
    Esc closes the list, a click picks. ``search_fn(text)`` runs on the worker; ``get_search_fn`` is called on
    the GUI thread right before so it can capture the current client. ``on_pick(part)`` receives the choice.
    """

    def __init__(
        self,
        parent: wx.Window,
        runner: Runner,
        get_search_fn: Callable[[], Callable[[str], list[PartInfo]] | None],
        on_pick: Callable[[PartInfo], None],
        placeholder: str,
        list_rows: int = 6,
        show_empty_search: bool = True,
        always_show_list: bool = False,
        what: str = "parts",
    ) -> None:
        """Build the field and the (initially hidden) list."""
        super().__init__(parent)
        self._runner = runner
        self._get_search_fn = get_search_fn
        self._on_pick = on_pick
        self._what = what
        self._show_empty = show_empty_search
        self._always = always_show_list  # dialogs: keep the list (empty) so the layout never jumps
        self._generation = 0
        self._results: list[PartInfo] = []
        self._list_rows = list_rows
        self._last_query: str | None = None
        # True from the first keystroke until the answer to the newest query arrives: the rows on screen
        # belong to an older query then and must not be picked (Enter / click would take the wrong part).
        self._stale = False
        self._inflight = False

        self.search = wx.SearchCtrl(self, style=wx.TE_PROCESS_ENTER)
        self.search.SetDescriptiveText(placeholder)
        self.search.ShowCancelButton(True)
        self.status = wx.StaticText(self, label="")
        self.status.SetForegroundColour(wx.Colour(colours.palette().grey_soft))
        self.list = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.BORDER_SIMPLE)
        for i, (title, w) in enumerate(
            (("IPN", px(150)), ("Name", px(230)), ("Rev", px(50)), ("Description", px(380)))
        ):
            self.list.InsertColumn(i, title, width=w)
        self._row_h = max(self.list.GetCharHeight() + px(8), px(20))
        self.list.SetMinSize((-1, self._row_h * list_rows + px(28)))

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.search, 0, wx.EXPAND)
        sizer.Add(self.status, 0, wx.TOP | wx.LEFT, px(4))
        sizer.Add(self.list, 0, wx.EXPAND | wx.TOP, px(2))
        self.SetSizer(sizer)
        if always_show_list:
            self.status.SetLabel(" ")
        else:
            self.list.Hide()
            self.status.Hide()
        self.list.Bind(wx.EVT_SIZE, self._on_list_size)

        self._timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_timer, self._timer)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        self.search.Bind(wx.EVT_TEXT, self._on_text)
        self.search.Bind(wx.EVT_TEXT_ENTER, lambda _e: self._enter())
        self.search.Bind(wx.EVT_SEARCH_CANCEL, self._on_cancel)
        self.search.Bind(wx.EVT_SET_FOCUS, self._on_focus)
        self.list.Bind(wx.EVT_LEFT_UP, self._on_list_click)
        self.list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda _e: self.pick_current())

    # -- lifecycle --------------------------------------------------------------------------------------

    def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
        """Stop the debounce timer when this panel is destroyed (the event also bubbles up from children)."""
        if event.GetEventObject() is self:
            self._timer.Stop()
            self._generation += 1
        event.Skip()

    def focus(self) -> None:
        """Put the keyboard cursor into the search field."""
        self.search.SetFocus()

    def reset(self) -> None:
        """Clear the text and close the list."""
        self._generation += 1
        self._timer.Stop()
        self._results = []
        self._inflight = False
        self._set_stale(False)
        self.search.ChangeValue("")
        self._close_list()

    def has_focus(self) -> bool:
        """True when the keyboard focus is in the field or the list."""
        focus = wx.Window.FindFocus()
        return bool(focus) and (focus is self.search or focus is self.list or self.search.IsDescendant(focus))

    # -- typing and searching ---------------------------------------------------------------------------

    def _on_text(self, _event: wx.CommandEvent) -> None:
        """Restart the debounce timer on every keystroke; the rows shown belong to an older text now."""
        self._set_stale(True)
        self._timer.StartOnce(SEARCH_DEBOUNCE_MS)

    @property
    def stale(self) -> bool:
        """True while the visible results are not those of the text in the field."""
        return self._stale

    def _set_stale(self, stale: bool) -> None:
        """Grey the result list out (and make it unclickable) while it does not match the typed text."""
        self._stale = stale
        if self:
            self.list.Enable(not stale)

    def _on_focus(self, event: wx.FocusEvent) -> None:
        """Offer the first matches as soon as the field gets the focus with nothing typed."""
        event.Skip()
        if self._show_empty and not self.search.GetValue() and self._last_query is None:
            self._timer.StartOnce(SEARCH_DEBOUNCE_MS)

    def _on_cancel(self, _event: wx.CommandEvent) -> None:
        """The field's cancel button: clear and close."""
        self.reset()

    def _on_timer(self, _event: wx.TimerEvent) -> None:
        """The pause after typing is over: search now."""
        self.search_now(self.search.GetValue())

    def search_now(self, text: str) -> None:
        """Start a search for ``text`` on a worker thread (also callable directly, without the debounce)."""
        text = text.strip()
        if not text and not self._show_empty:
            self._close_list()
            return
        fn = self._get_search_fn()
        if fn is None:
            self._show_status("Set the server address and token in Settings first.", error=True)
            return
        self._generation += 1
        gen = self._generation
        self._last_query = text
        self._inflight = True
        self._set_stale(True)
        self._show_status("Searching…")
        self._runner.run(
            lambda: fn(text),
            lambda res, g=gen, t=text: self._on_results(g, t, res),
            lambda exc, g=gen: self._on_error(g, exc),
        )

    def _on_results(self, gen: int, text: str, results: list[PartInfo]) -> None:
        """Show the answer unless a newer search has been started since."""
        if gen != self._generation or not self:
            return
        self._inflight = False
        self._set_stale(False)
        self._results = list(results)
        self.list.DeleteAllItems()
        if not results:
            self._hide_list()
            self._show_status(f"No {self._what} match “{text}”." if text else f"No {self._what} found.")
            self._relayout()
            return
        for p in results:
            idx = self.list.InsertItem(
                self.list.GetItemCount(), ("\U0001f512 " if p.locked else "") + (p.ipn or "—")
            )
            self.list.SetItem(idx, 1, p.name)
            self.list.SetItem(idx, 2, p.revision)
            self.list.SetItem(idx, 3, truncate(p.description, 200))
        # Only as tall as the answer (at most ``list_rows`` rows plus the header): no empty area.
        if not self._always:
            shown = min(len(results), self._list_rows)
            self.list.SetMinSize((-1, self._row_h * shown + px(34)))
        self.list.Select(0)
        self.list.Show()
        self._show_status(
            f"{len(results)} match{'es' if len(results) != 1 else ''} – "
            "↑↓ to move, Enter to pick, Esc to close"
        )
        self._relayout()

    def _on_error(self, gen: int, exc: BaseException) -> None:
        """Show a failed search under the field (the banner is for the main flow)."""
        if gen != self._generation or not self:
            return
        self._inflight = False
        self._results = []
        self._set_stale(False)
        self._hide_list()
        self._show_status(f"Search failed: {exc}", error=True)
        self._relayout()

    def _hide_list(self) -> None:
        """Hide the result list (dialogs keep it, emptied, so the layout does not jump)."""
        if self._always:
            self.list.DeleteAllItems()
        else:
            self.list.Hide()

    def _on_list_size(self, event: wx.SizeEvent) -> None:
        """Let the Description column take the width that is left."""
        event.Skip()
        wx.CallAfter(lambda: stretch_last_column(self.list) if self else None)

    def _show_status(self, text: str, error: bool = False) -> None:
        """Set the small line under the field."""
        pal = colours.palette()
        self.status.SetForegroundColour(wx.Colour(pal.error_text if error else pal.grey_soft))
        self.status.SetLabel(text)
        self.status.Show()
        self._relayout()

    def _close_list(self) -> None:
        """Hide the list and the status line."""
        self._hide_list()
        if self._always:
            self.status.SetLabel(" ")
        else:
            self.status.Hide()
        self._last_query = None
        self._relayout()

    def _relayout(self) -> None:
        """Re-run the layout of this panel and of the page that holds it."""
        self.Layout()
        self.InvalidateBestSize()
        top = self.GetParent()
        while top is not None and top.GetParent() is not None and not top.IsTopLevel():
            top.Layout()
            top = top.GetParent()
        if top is not None:
            top.Layout()

    # -- picking ----------------------------------------------------------------------------------------

    def selected_part(self) -> PartInfo | None:
        """The highlighted result, if any."""
        if self._stale:
            return None
        idx = self.list.GetFirstSelected()
        return self._results[idx] if 0 <= idx < len(self._results) else None

    def _enter(self) -> None:
        """Enter: pick the highlighted result; search right away when the typed text has no answer yet.

        While a search is running Enter does nothing: its answer is not in yet, and the rows on screen belong
        to an older text.
        """
        if self._stale:
            if self._inflight and not self._timer.IsRunning():
                return
            self._timer.Stop()
            self.search_now(self.search.GetValue())
        elif self.list.IsShown() and self.selected_part() is not None:
            self.pick_current()
        else:
            self._timer.Stop()
            self.search_now(self.search.GetValue())

    def pick_current(self) -> None:
        """Choose the highlighted result."""
        part = self.selected_part()
        if part is not None and self.list.IsShown():
            self._on_pick(part)

    def _on_list_click(self, event: wx.MouseEvent) -> None:
        """A click on a result picks it."""
        event.Skip()
        idx, _flags = self.list.HitTest(event.GetPosition())
        if not self._stale and 0 <= idx < len(self._results):
            self.list.Select(idx)
            wx.CallAfter(self.pick_current)

    def handle_key(self, event: wx.KeyEvent) -> bool:
        """Arrow / Enter / Esc while the field has the focus; True when the key was used."""
        if not self.has_focus():
            return False
        code = event.GetKeyCode()
        if code == wx.WXK_ESCAPE:
            if self.list.IsShown() or self.status.IsShown():
                self._generation += 1
                self._close_list()
                return True
            return False
        if (
            code in (wx.WXK_DOWN, wx.WXK_UP)
            and self.list.IsShown()
            and self.list.GetItemCount()
            and not self._stale
        ):
            cur = self.list.GetFirstSelected()
            nxt = min(max(cur + (1 if code == wx.WXK_DOWN else -1), 0), self.list.GetItemCount() - 1)
            self.list.Select(nxt)
            self.list.EnsureVisible(nxt)
            return True
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._enter()
            return True
        return False


INFO_NAME = "help-info-button"  # the window name of every (i) button (tests find them by it)


def info_button(parent: wx.Window, tip: str, topic: str, anchor: str = "") -> wx.BitmapButton:
    """An (i) button that opens the help at ``topic`` (and ``anchor`` within it).

    The help is shown by the ``show_help`` method of the top-level window, or, in a dialog, of the window that
    opened the dialog. The button never explains anything itself: the text lives in the help.
    """
    info = wx.BitmapButton(
        parent,
        # a bundle: wx picks the bitmap for the window's current scaling (crisp, follows monitor moves)
        bitmap=wx.ArtProvider.GetBitmapBundle(wx.ART_INFORMATION, wx.ART_BUTTON, wx.Size(16, 16)),
        style=wx.BORDER_NONE,
        name=INFO_NAME,
    )
    info.SetToolTip(tip + "\n(click: opens the help)")
    info.help_target = (topic, anchor)  # type: ignore[attr-defined]  # for tests and tools

    def show(_evt: wx.CommandEvent) -> None:
        """Ask the window that can show the help: the top-level one, else (a dialog) its opener."""
        top = info.GetTopLevelParent()
        for win in (top, top.GetParent()):
            if win is not None and hasattr(win, "show_help"):
                win.show_help(topic, anchor)
                return

    info.Bind(wx.EVT_BUTTON, show)
    return info


class Badge(wx.Control):
    """A pill-shaped button: rounded, tinted in one hue, small bold text.

    It reacts to the mouse (hover, pressed), takes the keyboard focus (a ring is drawn while it has it;
    Space or Enter press it), shows a tooltip and sends ``wx.EVT_BUTTON`` like a ``wx.Button``, so
    ``Bind(wx.EVT_BUTTON, ...)`` works. Sizes are in DIP (``FromDIP``).
    """

    PAD_X, PAD_Y = 11, 4  # DIP

    def __init__(self, parent: wx.Window, label: str, hue: str, tip: str = "") -> None:
        """A badge with ``label`` in the colour ``hue`` (``#rrggbb``) and the tooltip ``tip``."""
        super().__init__(parent, style=wx.BORDER_NONE | wx.WANTS_CHARS)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self._label = label
        self._hue = hue
        self._hover = False
        self._down = False
        self.SetName(label)
        self.SetLabel(label)
        if tip:
            self.SetToolTip(tip)
        self.SetCursor(wx.Cursor(wx.CURSOR_HAND))
        for evt, fn in (
            (wx.EVT_PAINT, self._paint),
            (wx.EVT_ENTER_WINDOW, lambda _e: self._set(hover=True)),
            (wx.EVT_LEAVE_WINDOW, lambda _e: self._set(hover=False)),
            (wx.EVT_LEFT_DOWN, self._left_down),
            (wx.EVT_LEFT_UP, self._left_up),
            (wx.EVT_MOUSE_CAPTURE_LOST, lambda _e: self._set(down=False)),
            (wx.EVT_KEY_DOWN, self._key_down),
            (wx.EVT_KEY_UP, self._key_up),
            (wx.EVT_SET_FOCUS, lambda _e: self.Refresh()),
            (wx.EVT_KILL_FOCUS, lambda _e: self.Refresh()),
        ):
            self.Bind(evt, fn)
        self.SetInitialSize()

    def AcceptsFocus(self) -> bool:  # noqa: N802 - wx hook
        """A badge takes the keyboard focus (Tab reaches it) while it is shown and enabled."""
        return self.IsShown() and self.IsEnabled()

    def Enable(self, enable: bool = True) -> bool:  # noqa: N802 - wx API
        """Enable or disable the badge (a disabled one is drawn grey and ignores the mouse)."""
        changed = super().Enable(enable)
        if not enable:
            self._down = self._hover = False
        self.Refresh()
        return changed

    def _font(self) -> wx.Font:
        """Small bold text: the control's font, bold, a little smaller."""
        return wx.Font(self.GetFont()).Bold().Scaled(0.92)

    def DoGetBestSize(self) -> wx.Size:  # noqa: N802 - wx hook
        """The text plus the padding (measured with the bold font)."""
        dc = wx.ClientDC(self)
        dc.SetFont(self._font())
        tw, th = dc.GetTextExtent(self._label)
        return wx.Size(tw + 2 * self.FromDIP(self.PAD_X), th + 2 * self.FromDIP(self.PAD_Y))

    def _set(self, hover: bool | None = None, down: bool | None = None) -> None:
        """Change the hover / pressed state and redraw when it changed."""
        if hover is not None and hover != self._hover:
            self._hover = hover
            self.Refresh()
        if down is not None and down != self._down:
            self._down = down
            self.Refresh()

    def _fire(self) -> None:
        """Send the button event (as a ``wx.Button`` would)."""
        evt = wx.CommandEvent(wx.wxEVT_BUTTON, self.GetId())
        evt.SetEventObject(self)
        self.GetEventHandler().ProcessEvent(evt)

    def _left_down(self, evt: wx.MouseEvent) -> None:
        """Pressed: take the focus and the mouse until the button is released."""
        if not self.IsEnabled():
            return
        self.SetFocus()
        self._set(down=True)
        if not self.HasCapture():
            self.CaptureMouse()

    def _left_up(self, evt: wx.MouseEvent) -> None:
        """Released: when the pointer is still over the badge, it was clicked."""
        if self.HasCapture():
            self.ReleaseMouse()
        was_down = self._down
        self._set(down=False)
        inside = self.GetClientRect().Contains(evt.GetPosition())
        self._set(hover=inside)
        if was_down and inside and self.IsEnabled():
            self._fire()

    def _key_down(self, evt: wx.KeyEvent) -> None:
        """Space or Enter press the badge (it fires when the key is released); Tab etc. go on."""
        if evt.GetKeyCode() in (wx.WXK_SPACE, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and self.IsEnabled():
            self._set(down=True)
        else:
            evt.Skip()

    def _key_up(self, evt: wx.KeyEvent) -> None:
        """The key came up: fire when the badge was pressed by the keyboard."""
        if (
            self._down
            and not self.HasCapture()
            and evt.GetKeyCode() in (wx.WXK_SPACE, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)
        ):
            self._set(down=False)
            self._fire()
        else:
            evt.Skip()

    def _paint(self, _evt: wx.PaintEvent) -> None:
        """Draw the pill: tinted fill and outline, the label centred, a focus ring outside while focused."""
        from .tabbook import badge_fill_colours, colour, palette_for

        dc = wx.AutoBufferedPaintDC(self)
        pal = palette_for(self.GetParent().GetBackgroundColour())
        dc.SetBackground(wx.Brush(colour(pal.bg)))
        dc.Clear()
        gc = wx.GraphicsContext.Create(dc)
        if gc is None:
            return
        w, h = self.GetClientSize()
        state = (
            "disabled"
            if not self.IsEnabled()
            else "pressed"
            if self._down
            else "hover"
            if self._hover
            else "normal"
        )
        fill, text, outline = badge_fill_colours(self._hue, state, pal)
        ring = self.FromDIP(2) if self.HasFocus() else 0
        gc.SetBrush(wx.Brush(colour(fill)))
        gc.SetPen(wx.Pen(colour(outline), 1))
        gc.DrawRoundedRectangle(
            ring + 0.5, ring + 0.5, w - 2 * ring - 1, h - 2 * ring - 1, (h - 2 * ring - 1) / 2
        )
        if ring:
            gc.SetBrush(wx.TRANSPARENT_BRUSH)
            gc.SetPen(wx.Pen(colour(pal.accent), max(1, self.FromDIP(1))))
            gc.DrawRoundedRectangle(0.5, 0.5, w - 1, h - 1, (h - 1) / 2)
        gc.SetFont(self._font(), colour(text))
        tw, th = gc.GetTextExtent(self._label)[:2]
        gc.DrawText(self._label, (w - tw) / 2, (h - th) / 2)
