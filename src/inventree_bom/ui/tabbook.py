"""The window's tabs: a coloured strip drawn over a ``wx.Simplebook``, in place of ``wx.Notebook``.

Native Windows tabs cannot be coloured one by one. Each tab gets a pastel colour of its own; the selected
tab is marked (stronger tint, bold label, an underline in the full colour, a focus ring while the strip has
the focus).

The idea and the colour recipe are those of the GroundTruth plugin's tab book. The palette is derived from the
window's own background (a dark system appearance gives dark tabs) instead of a theme module.

:class:`TabBook` keeps the ``wx.Notebook`` calls the window and its tests use (``AddPage``, ``SetSelection``,
``GetSelection``, ``GetPageText``, ``GetPageCount``, ``GetCurrentPage``, the page-changed events). The strip
is a sibling widget (``book.strip``) that the window lays out above the book. No wx objects exist at import
time.
"""

from __future__ import annotations

from dataclasses import dataclass

import wx

# The hues of the tabs and of the badges that go with them (mid tones; tints and shades are mixed from them).
HUE_BOM = "#3b82f6"  # blue
HUE_SETTINGS = "#8b5cf6"  # violet
HUE_CHANGE = "#f59e0b"  # amber
HUE_OPEN = "#14b8a6"  # teal


@dataclass(frozen=True)
class Palette:
    """The neutral colours one background needs (hex strings); the hues come on top of them."""

    dark: bool
    bg: str  # the surface the strip or the badge sits on
    border: str
    text: str
    muted: str
    accent: str  # focus rings
    hover: str  # neutral hover fill


def rgb(hex_: str) -> tuple[float, float, float]:
    """``(r, g, b)`` of a ``#rrggbb`` string, each 0..1."""
    h = hex_.lstrip("#")
    return int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255


def to_hex(c: wx.Colour) -> str:
    """A ``wx.Colour`` as ``#rrggbb``."""
    return f"#{c.Red():02x}{c.Green():02x}{c.Blue():02x}"


def mix(a: str, b: str, t: float) -> str:
    """The colour a share ``t`` of the way from ``b`` to ``a`` (``t`` = 1 gives ``a``, 0 gives ``b``)."""
    return "#" + "".join(
        f"{round(255 * (t * x + (1 - t) * y)):02x}" for x, y in zip(rgb(a), rgb(b), strict=True)
    )


def colour(hex_: str, alpha: int = 255) -> wx.Colour:
    """A ``#rrggbb`` string as a ``wx.Colour``."""
    h = hex_.lstrip("#")
    return wx.Colour(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def is_dark_colour(c: wx.Colour) -> bool:
    """True when a background colour is dark (relative luminance below one half)."""
    return (0.2126 * c.Red() + 0.7152 * c.Green() + 0.0722 * c.Blue()) < 128


def palette_for(bg: wx.Colour) -> Palette:
    """The palette for a surface of colour ``bg`` (dark when the surface is dark: the system's dark mode)."""
    b = to_hex(bg)
    if is_dark_colour(bg):
        return Palette(
            True, b, mix("#ffffff", b, 0.22), "#e7e9ee", "#9aa3b2", "#4cc2ff", mix("#ffffff", b, 0.10)
        )
    return Palette(
        False, b, mix("#000000", b, 0.16), "#1f2328", "#5f6b7a", "#0a84c6", mix("#000000", b, 0.06)
    )


def tab_colours(hue: str, selected: bool, hover: bool, pal: Palette) -> tuple[str, str, str | None]:
    """``(fill, text, underline or None)`` of one tab.

    A pastel tint of its hue over the surface (stronger when hovered, strongest when selected), the label in a
    deep shade of the hue (light) or a pale one (dark), the full hue as the selected tab's underline.
    """
    share = 0.34 if selected else 0.25 if hover else 0.16
    if pal.dark:
        return mix(hue, pal.bg, share), mix(hue, "#ffffff", 0.45), hue if selected else None
    return mix(hue, "#ffffff", share + 0.04), mix(hue, "#000000", 0.55), hue if selected else None


def badge_fill_colours(hue: str, state: str, pal: Palette) -> tuple[str, str, str]:
    """``(fill, text, outline)`` of a badge in state ``normal`` / ``hover`` / ``pressed`` / ``disabled``."""
    if state == "disabled":
        return mix(pal.muted, pal.bg, 0.12), mix(pal.muted, pal.bg, 0.7), mix(pal.muted, pal.bg, 0.2)
    share = {"normal": 0.30, "hover": 0.46, "pressed": 0.60}[state]
    if pal.dark:
        return mix(hue, pal.bg, share), mix(hue, "#ffffff", 0.55), mix(hue, pal.bg, min(share + 0.25, 1))
    return (
        mix(hue, "#ffffff", share),
        mix(hue, "#000000", 0.55),
        mix(hue, "#ffffff", min(share + 0.30, 1)),
    )


class TabBook(wx.Simplebook):
    """The pages (a ``wx.Simplebook``: no tabs of its own) and their strip.

    The strip (``strip``) is laid out by the window above the book. ``AddPage`` takes the tab's hue; every
    change of page redraws the strip.
    """

    def __init__(self, parent: wx.Window) -> None:
        """An empty book in ``parent``, with its strip (also a child of ``parent``)."""
        super().__init__(parent)
        self.hues: list[str] = []
        self.tips: list[str] = []
        self.strip = TabStrip(parent, self)
        self.Bind(wx.EVT_BOOKCTRL_PAGE_CHANGED, self._on_page_changed)

    def _on_page_changed(self, event: wx.BookCtrlEvent) -> None:
        """The shown page changed: redraw the strip, and pass the event on."""
        event.Skip()
        self.strip.Refresh()

    def AddPage(  # noqa: N802 - the wx.Notebook API
        self, page: wx.Window, text: str, select: bool = False, hue: str = HUE_BOM, tip: str = ""
    ) -> bool:
        """Add ``page`` with the tab label ``text`` in colour ``hue`` (``tip``: the tab's tooltip)."""
        self.hues.append(hue)
        self.tips.append(tip)
        done = super().AddPage(page, text, select)
        self.strip.changed()
        return done

    def step(self, step: int) -> None:
        """Show the tab ``step`` places before (< 0) or after the shown one, round the ends."""
        n = self.GetPageCount()
        if n:
            self.SetSelection((self.GetSelection() + (1 if step > 0 else -1)) % n)

    def SetSelection(self, page: int) -> int:  # noqa: N802 - the wx.Notebook API
        """Show page ``page`` (with the page-changed events, as ``wx.Notebook`` does) and mark its tab."""
        old = super().SetSelection(page)
        self.strip.Refresh()
        return old

    def ChangeSelection(self, page: int) -> int:  # noqa: N802 - the wx.Notebook API
        """Show page ``page`` without events and mark its tab."""
        old = super().ChangeSelection(page)
        self.strip.Refresh()
        return old


class TabStrip(wx.Control):
    """The row of tabs over a :class:`TabBook`.

    Rounded-top tabs drawn with a ``wx.GraphicsContext`` (anti-aliased, in device pixels, sizes from
    ``FromDIP`` so they follow the display's scaling), a baseline under the row and the selected tab's
    underline. A click, or Left / Right / Home / End with the focus on the strip, changes the page. Widths
    come from the bold font for every tab, so the selected tab turning bold moves nothing.
    """

    PAD_X, PAD_Y, TOP, SPACE, RADIUS, BAR = 18, 8, 6, 4, 8, 3  # DIP

    def __init__(self, parent: wx.Window, book: TabBook) -> None:
        """The strip of ``book``, in ``parent``; it paints itself entirely."""
        super().__init__(parent, style=wx.BORDER_NONE | wx.WANTS_CHARS | wx.FULL_REPAINT_ON_RESIZE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetName("Tabs")
        self.book = book
        self._hover: int | None = None
        for evt, fn in (
            (wx.EVT_PAINT, self._paint),
            (wx.EVT_LEFT_DOWN, self._left_down),
            (wx.EVT_MOTION, self._motion),
            (wx.EVT_LEAVE_WINDOW, lambda _e: self._set_hover(None)),
            (wx.EVT_KEY_DOWN, self._key),
            (wx.EVT_SET_FOCUS, lambda _e: self.Refresh()),
            (wx.EVT_KILL_FOCUS, lambda _e: self.Refresh()),
        ):
            self.Bind(evt, fn)
        self.SetInitialSize()

    def AcceptsFocus(self) -> bool:  # noqa: N802 - wx hook
        """The strip can take the keyboard focus (Left / Right then change the tab)."""
        return self.IsShown() and self.IsEnabled()

    def changed(self) -> None:
        """A page was added or renamed: measure again and redraw."""
        self.InvalidateBestSize()
        self.Refresh()

    def _font(self, bold: bool) -> wx.Font:
        """The strip's font (the control's, bold when asked)."""
        f = wx.Font(self.GetFont())
        return f.Bold() if bold else f

    def DoGetBestSize(self) -> wx.Size:  # noqa: N802 - wx hook
        """As tall as a tab with its padding, the top margin and the underline."""
        h = (
            self.GetCharHeight()
            + 2 * self.FromDIP(self.PAD_Y)
            + self.FromDIP(self.TOP)
            + self.FromDIP(self.BAR)
        )
        return wx.Size(sum(w for _, w in self.tab_rects()) + self.FromDIP(16), h)

    def tab_rects(self) -> list[tuple[int, int]]:
        """``(x, width)`` of every tab, left to right, in device pixels (label measured in the bold font)."""
        dc = wx.ClientDC(self)
        dc.SetFont(self._font(True))
        x, out = self.FromDIP(8), []
        for k in range(self.book.GetPageCount()):
            w = dc.GetTextExtent(self.book.GetPageText(k))[0] + 2 * self.FromDIP(self.PAD_X)
            out.append((x, w))
            x += w + self.FromDIP(self.SPACE)
        return out

    def hit(self, x: int) -> int | None:
        """The tab at ``x`` (device pixels from the left), or None."""
        for k, (x0, w) in enumerate(self.tab_rects()):
            if x0 <= x < x0 + w:
                return k
        return None

    def _set_hover(self, k: int | None) -> None:
        """Mark tab ``k`` as under the mouse (None: none), with its tooltip, and redraw when that changed."""
        if k == self._hover:
            return
        self._hover = k
        self.SetCursor(wx.Cursor(wx.CURSOR_HAND if k is not None else wx.CURSOR_DEFAULT))
        tip = self.book.tips[k] if k is not None and k < len(self.book.tips) else ""
        if tip:
            self.SetToolTip(tip)
        else:
            self.UnsetToolTip()
        self.Refresh()

    def _motion(self, evt: wx.MouseEvent) -> None:
        """The mouse moved: the tab under it lights up."""
        self._set_hover(self.hit(evt.GetX()))

    def _left_down(self, evt: wx.MouseEvent) -> None:
        """A click on a tab shows its page (and the strip takes the focus, as a native tab would)."""
        k = self.hit(evt.GetX())
        if k is not None and k != self.book.GetSelection():
            self.book.SetSelection(k)
        evt.Skip()

    def _key(self, evt: wx.KeyEvent) -> None:
        """Left / Right (focus on the strip): the page before / after; Home / End: the first / last."""
        code = evt.GetKeyCode()
        if code in (wx.WXK_LEFT, wx.WXK_RIGHT):
            self.book.step(-1 if code == wx.WXK_LEFT else 1)
        elif code == wx.WXK_HOME:
            self.book.SetSelection(0)
        elif code == wx.WXK_END:
            self.book.SetSelection(max(self.book.GetPageCount() - 1, 0))
        else:
            evt.Skip()

    def _paint(self, _evt: wx.PaintEvent) -> None:
        """(EVT_PAINT) Draw the strip into a double-buffered DC."""
        dc = wx.AutoBufferedPaintDC(self)
        # the surface of the top bar above (a frame's own background is the grey of the MDI workspace)
        pal = palette_for(wx.SystemSettings.GetColour(wx.SYS_COLOUR_BTNFACE))
        dc.SetBackground(wx.Brush(colour(pal.bg)))
        dc.Clear()
        gc = wx.GraphicsContext.Create(dc)
        if gc is None:
            return
        self._draw(gc, pal)

    def _draw(self, gc: wx.GraphicsContext, pal: Palette) -> None:
        """Draw the baseline and every tab.

        Each tab: a tinted fill with rounded top corners, the label, and for the selected tab an underline
        and, while the strip has the focus, a ring inside it.
        """
        w, h = self.GetClientSize()
        top, r, bar = self.FromDIP(self.TOP), self.FromDIP(self.RADIUS), self.FromDIP(self.BAR)
        bottom = h - bar + 1
        gc.SetPen(wx.Pen(colour(pal.border), 1))
        gc.StrokeLine(0, h - 0.5, w, h - 0.5)
        sel = self.book.GetSelection()
        for k, (x, tw) in enumerate(self.tab_rects()):
            fill, text, underline = tab_colours(self.book.hues[k], k == sel, k == self._hover, pal)
            gc.PushState()
            gc.Clip(x, 0, tw, h)
            gc.SetBrush(wx.Brush(colour(fill)))
            gc.SetPen(wx.TRANSPARENT_PEN)
            # a rounded rectangle running below the strip: only its top corners show as round
            gc.DrawRoundedRectangle(x + 0.5, top + 0.5, tw - 1, h - top + r, r)
            if underline is not None:
                gc.SetBrush(wx.Brush(colour(underline)))
                gc.DrawRectangle(x, h - bar, tw, bar)
            gc.SetFont(self._font(k == sel), colour(text))
            label = self.book.GetPageText(k)
            lw, lh = gc.GetTextExtent(label)[:2]
            gc.DrawText(label, x + (tw - lw) / 2, top + (bottom - top - lh) / 2)
            if k == sel and self.HasFocus():
                gc.SetBrush(wx.TRANSPARENT_BRUSH)
                gc.SetPen(wx.Pen(colour(pal.accent), max(1, self.FromDIP(1))))
                inset = self.FromDIP(3) + 0.5
                gc.DrawRoundedRectangle(
                    x + inset, top + inset, tw - 2 * inset, bottom - top - 2 * inset, max(r - 3, 2)
                )
            gc.PopState()


class HelpIcon(wx.Control):
    """The round "?" at the right end of the tab row.

    It paints the same band as :class:`TabStrip` (surface and baseline), so the row looks like one strip, and
    draws a circle in the Help colour (the BOM tab's blue, as the badges) with a bold "?" inside, with a
    ``wx.GraphicsContext`` in device pixels (crisp at any scaling). It reacts to the mouse (hover, pressed),
    takes the keyboard focus (a ring while it has it; Space or Enter press it), shows a tooltip, has the
    accessible name "Help" and sends ``wx.EVT_BUTTON`` like a ``wx.Button``.
    """

    SIZE, MARGIN = 26, 8  # DIP: the circle's diameter and the gap to the window's right edge

    def __init__(self, parent: wx.Window, tip: str = "Help (F1)") -> None:
        """An icon in ``parent`` (the window that holds the tab row) with the tooltip ``tip``."""
        super().__init__(parent, style=wx.BORDER_NONE | wx.WANTS_CHARS | wx.FULL_REPAINT_ON_RESIZE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetName("Help")
        self.SetLabel("Help")
        self.SetToolTip(tip)
        self.SetCursor(wx.Cursor(wx.CURSOR_HAND))
        self._hover = False
        self._down = False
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
        """Tab reaches the icon while it is shown and enabled."""
        return self.IsShown() and self.IsEnabled()

    def DoGetBestSize(self) -> wx.Size:  # noqa: N802 - wx hook
        """The circle plus the margin on the right; the height comes from the row (the sizer stretches it)."""
        return wx.Size(self.FromDIP(self.SIZE + self.MARGIN + 4), self.FromDIP(self.SIZE + 6))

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

    def _left_down(self, _evt: wx.MouseEvent) -> None:
        """Pressed: take the focus and the mouse until the button is released."""
        self.SetFocus()
        self._set(down=True)
        if not self.HasCapture():
            self.CaptureMouse()

    def _left_up(self, evt: wx.MouseEvent) -> None:
        """Released: when the pointer is still over the icon, it was clicked."""
        if self.HasCapture():
            self.ReleaseMouse()
        was_down = self._down
        self._set(down=False)
        inside = self.GetClientRect().Contains(evt.GetPosition())
        self._set(hover=inside)
        if was_down and inside:
            self._fire()

    def _key_down(self, evt: wx.KeyEvent) -> None:
        """Space or Enter press the icon (it fires when the key is released); other keys go on."""
        if evt.GetKeyCode() in (wx.WXK_SPACE, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._set(down=True)
        else:
            evt.Skip()

    def _key_up(self, evt: wx.KeyEvent) -> None:
        """The key came up: fire when the icon was pressed by the keyboard."""
        if (
            self._down
            and not self.HasCapture()
            and evt.GetKeyCode() in (wx.WXK_SPACE, wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER)
        ):
            self._set(down=False)
            self._fire()
        else:
            evt.Skip()

    def circle_rect(self) -> wx.Rect:
        """The circle's bounding box in client pixels: centred in the tab area (above the baseline)."""
        w, h = self.GetClientSize()
        d = self.FromDIP(self.SIZE)
        top, bar = self.FromDIP(TabStrip.TOP), self.FromDIP(TabStrip.BAR)
        cy = top + (h - bar - top) / 2
        return wx.Rect(w - self.FromDIP(self.MARGIN) - d, round(cy - d / 2), d, d)

    def _paint(self, _evt: wx.PaintEvent) -> None:
        """Draw the strip's band, then the circle with its "?" (hover / pressed tints, a focus ring)."""
        dc = wx.AutoBufferedPaintDC(self)
        pal = palette_for(wx.SystemSettings.GetColour(wx.SYS_COLOUR_BTNFACE))  # as the strip's band
        dc.SetBackground(wx.Brush(colour(pal.bg)))
        dc.Clear()
        gc = wx.GraphicsContext.Create(dc)
        if gc is None:
            return
        w, h = self.GetClientSize()
        gc.SetPen(wx.Pen(colour(pal.border), 1))
        gc.StrokeLine(0, h - 0.5, w, h - 0.5)  # the strip's baseline continues under the icon
        state = "pressed" if self._down else "hover" if self._hover else "normal"
        fill, text, outline = badge_fill_colours(HUE_BOM, state, pal)
        r = self.circle_rect()
        gc.SetBrush(wx.Brush(colour(fill)))
        gc.SetPen(wx.Pen(colour(outline), 1))
        gc.DrawEllipse(r.x + 0.5, r.y + 0.5, r.width - 1, r.height - 1)
        font = wx.Font(self.GetFont()).Bold()
        font.SetPixelSize(wx.Size(0, round(r.height * 0.62)))
        gc.SetFont(font, colour(text))
        tw, th = gc.GetTextExtent("?")[:2]
        gc.DrawText("?", r.x + (r.width - tw) / 2, r.y + (r.height - th) / 2)
        if self.HasFocus():
            gap = self.FromDIP(2)
            gc.SetBrush(wx.TRANSPARENT_BRUSH)
            gc.SetPen(wx.Pen(colour(pal.accent), max(1, self.FromDIP(1))))
            gc.DrawEllipse(r.x - gap + 0.5, r.y - gap + 0.5, r.width + 2 * gap - 1, r.height + 2 * gap - 1)
