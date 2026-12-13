"""The plugin's help window (the text is ``help.html`` next to this file).

It opens at the topic of the page shown (the ? icon right of the tabs, F1) or at the setting an (i) button
belongs to. Links within the page jump to their section; others open in the web browser.

Two ways to show it. Where a browser engine is available (``wx.html2.WebView``: Edge WebView2 on Windows,
WebKit on macOS; KiCad 10's wxPython has both) the page is :func:`modern_page`: help.html's text as one card
per section in ``help_shell.html``, with a sidebar of the sections that marks the one in view, a search box
(Ctrl+F) and light or dark colours. Otherwise, or with ``INVENTREE_BOM_HELP_CLASSIC`` set, wx's own simple
HTML view shows :func:`page`. help.html is written for both: plain HTML that wx's renderer understands, which
:func:`modern_page` turns into sections.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import wx
import wx.html

from .. import __version__
from .dpi import clamp_to_display
from .icons import set_window_icon

PAGE = Path(__file__).with_name("help.html")
SHELL = Path(__file__).with_name("help_shell.html")
# Set (to anything): wx's simple HTML view instead of the browser engine.
CLASSIC_ENV = "INVENTREE_BOM_HELP_CLASSIC"
THEME_ENV = "INVENTREE_BOM_HELP_THEME"  # "light" or "dark": instead of the system's appearance

# The sections of help.html, in its order; the anchor of a section is its topic.
TOPICS = (
    "start",
    "workflow",
    "table",
    "ids",
    "grouping",
    "skipped",
    "existing",
    "blocks",
    "unmatched",
    "report",
    "settings",
    "security",
    "troubleshooting",
    "limits",
)
# The sidebar's groups, by section; a section not listed goes under "More".
GROUPS = (
    ("Getting started", ("start",)),
    (
        "The BOM page",
        ("workflow", "table", "ids", "grouping", "skipped", "existing", "blocks", "unmatched", "report"),
    ),
    ("Reference", ("settings", "security", "troubleshooting", "limits")),
)
# The page a tab's help opens at (the labels of the window's notebook pages).
TAB_TOPICS = {"bom": "workflow", "settings": "settings"}
# The anchors HelpWindow.show takes besides the TOPICS: a paragraph within a section, named <section>-<what>
# (an (i) button next to a setting opens the help there).
ANCHOR = re.compile(r"[a-z]+-[a-z0-9-]+")
LOAD_WAIT_MS = 8000  # the browser engine's page not there by then: the simple view instead


@dataclass(frozen=True)
class Palette:
    """The colours of one theme (CSS variables of the modern page, body colours of the simple view)."""

    dark: bool
    bg: str
    panel: str
    card: str
    border: str
    text: str
    muted: str
    accent: str
    warn: str


LIGHT = Palette(False, "#f4f6f8", "#eaeef2", "#ffffff", "#d8dee5", "#1f2933", "#62707d", "#0a6f8f", "#b45309")
DARK = Palette(True, "#14181d", "#1a2026", "#1f262d", "#323b45", "#e3e8ed", "#97a3af", "#4cc2d6", "#f0a950")


def system_is_dark() -> bool:
    """True when the system's appearance is dark (``INVENTREE_BOM_HELP_THEME`` light / dark overrides it)."""
    forced = os.environ.get(THEME_ENV, "").strip().lower()
    if forced in ("light", "dark"):
        return forced == "dark"
    try:
        return bool(wx.SystemSettings.GetAppearance().IsDark())
    except Exception:  # noqa: BLE001 - an old wx or no display information: light
        return False


def palette(dark: bool | None = None) -> Palette:
    """The dark or light colours (``None``: the system's appearance)."""
    return DARK if (system_is_dark() if dark is None else dark) else LIGHT


def _rgba(hex_: str, alpha: float) -> str:
    """A ``#rrggbb`` colour with transparency, for CSS."""
    r, g, b = (int(hex_[i : i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r}, {g}, {b}, {alpha})"


def css_vars(pal: Palette) -> str:
    """The shell's colours as CSS custom properties (the body of ``:root { ... }``)."""
    values = {
        "bg": pal.bg,
        "panel": pal.panel,
        "card": pal.card,
        "border": pal.border,
        "text": pal.text,
        "muted": pal.muted,
        "accent": pal.accent,
        "warn": pal.warn,
        "accent-soft": _rgba(pal.accent, 0.16),
        "hover": _rgba(pal.text, 0.06),
        "zebra": _rgba(pal.text, 0.025),
        "code": _rgba(pal.text, 0.06),
        "mark": _rgba(pal.warn, 0.45 if pal.dark else 0.55),
        "shadow": "rgba(0, 0, 0, 0.35)" if pal.dark else "rgba(15, 23, 42, 0.07)",
    }
    return "\n".join(f"  --{k}: {v};" for k, v in values.items())


def page(dark: bool | None = None) -> str:
    """help.html in the theme's colours, as wx's simple HTML view shows it."""
    pal = palette(dark)
    text = PAGE.read_text(encoding="utf-8")
    for key, value in (("@BG@", pal.bg), ("@TEXT@", pal.text), ("@LINK@", pal.accent), ("@WARN@", pal.warn)):
        text = text.replace(key, value)
    return text


def sections() -> tuple[str, list[tuple[str, str, str]]]:
    """Split help.html into (its introduction, [(anchor, title, body)] per section).

    The page's parts between its ``<hr>`` lines each start with ``<a name="X"></a><h3>Title</h3>``; the
    contents list of the introduction is left out (the sidebar takes its place).
    """
    text = PAGE.read_text(encoding="utf-8")
    match = re.search(r"<body[^>]*>(.*)</body>", text, re.S)
    assert match is not None, "help.html has no body"
    head, _, rest = match.group(1).partition("<hr>")
    intro = re.sub(r"<p><b>Contents</b></p>.*$", "", head, flags=re.S)
    intro = re.sub(r"<a name=\"top\"></a>|<h2>.*?</h2>", "", intro, flags=re.S).strip()
    out: list[tuple[str, str, str]] = []
    for chunk in rest.split("<hr>"):
        m = re.match(r'\s*<a name="([^"]+)"></a>\s*<h3>(.*?)</h3>(.*)$', chunk, re.S)
        if m:
            out.append((m.group(1), m.group(2).strip(), m.group(3)))
        elif out:  # an <hr> inside a section stays with that section
            a, t, b = out[-1]
            out[-1] = (a, t, b + chunk)
    return intro, out


def anchors() -> set[str]:
    """Every anchor help.html defines (``<a name="...">``): the sections' and the paragraphs' within them."""
    return set(re.findall(r'<a name="([^"]+)"', PAGE.read_text(encoding="utf-8")))


def _modern_html(fragment: str) -> str:
    """help.html's markup for the browser engine.

    Anchors become ids (an anchor in front of a heading goes onto the heading), the orange marks styled spans,
    a coloured table cell an inline style (the page's own zebra rule would paint over the plain attribute) and
    wx's table attributes are left to the style sheet.
    """
    fragment = re.sub(r'<a name="([^"]+)"></a>\s*<(h[45])>', r'<\2 id="\1">', fragment)
    fragment = re.sub(r'<a name="([^"]+)"></a>', r'<a id="\1"></a>', fragment)
    warn = r'<font color="@WARN@">(.*?)</font>'
    fragment = re.sub(warn, r'<span class="warn">\1</span>', fragment, flags=re.S)
    fragment = re.sub(
        r'<td bgcolor="(#[0-9A-Fa-f]{6})">',
        r'<td style="background:\1; color:#1b1b1b">',
        fragment,
    )
    fragment = re.sub(r"<table[^>]*>", "<table>", fragment)
    return re.sub(r"\s(?:valign|align)='?\"?[a-z]+'?\"?", "", fragment)


def nav_html(found: list[tuple[str, str, str]]) -> str:
    """The sidebar: the sections under their GROUPS, in the page's order within a group."""
    titles = {a: re.sub(r"<[^>]+>", "", t) for a, t, _ in found}
    seen: set[str] = set()
    lines: list[str] = []
    for group, ids in GROUPS + (("More", tuple(a for a, _, _ in found)),):
        items = [a for a in ids if a in titles and a not in seen]
        if not items:
            continue
        lines.append(f'<div class="group">{group}</div>')
        for a in items:
            seen.add(a)
            lines.append(f'<a href="#{a}">{titles[a]}</a>')
    return "\n".join(lines)


def modern_page(dark: bool | None = None) -> str:
    """The help for the browser engine: help_shell.html with help.html's sections as cards."""
    intro, found = sections()
    content = [
        f'<header class="intro" id="top"><h1>InvenTree BOM Upload help</h1>{_modern_html(intro)}</header>'
    ]
    for anchor, title, body in found:
        content.append(f'<section id="{anchor}"><h3>{title}</h3>{_modern_html(body)}</section>')
    shell = SHELL.read_text(encoding="utf-8")
    for key, value in (
        ("@VARS@", css_vars(palette(dark))),
        ("@VERSION@", __version__),
        ("@NAV@", nav_html(found)),
        ("@CONTENT@", "\n".join(content)),
    ):
        shell = shell.replace(key, value)
    return shell


def topic_of(tab: str) -> str:
    """The section for a notebook page's label ("BOM", "Settings"); the start for any other."""
    return TAB_TOPICS.get(tab.strip().lower(), "start")


def _webview_backend():
    """The browser engine to show the help with (WebView2 on Windows, the platform's own elsewhere), or None.

    None when wx.html2 is missing, the engine is not installed (an old Windows without the WebView2 runtime)
    or ``INVENTREE_BOM_HELP_CLASSIC`` is set.
    """
    if os.environ.get(CLASSIC_ENV):
        return None
    try:
        import wx.html2 as webview
    except ImportError:
        return None
    backend = webview.WebViewBackendEdge if sys.platform == "win32" else webview.WebViewBackendDefault
    try:
        return backend if webview.WebView.IsBackendAvailable(backend) else None
    except Exception:  # noqa: BLE001 - an engine that cannot even be asked
        return None


class HelpWindow(wx.Frame):
    """The help window.

    :func:`modern_page` in a browser engine where there is one, else :func:`page` in wx's simple HTML view
    (``self.html``).
    """

    def __init__(
        self, parent: wx.Window, topic: str = "start", anchor: str = "", dark: bool | None = None
    ) -> None:
        """Open over ``parent`` at ``topic`` (or ``anchor`` within it); ``dark`` None follows the system."""
        size = clamp_to_display(parent.FromDIP(wx.Size(1080, 780)))
        super().__init__(parent, title="InvenTree BOM Upload help", size=size)
        self._dark = dark
        set_window_icon(self)
        self.SetBackgroundColour(wx.Colour(palette(dark).bg))
        self.view = None  # the browser engine's view, when there is one
        self.html: wx.html.HtmlWindow | None = None  # wx's simple HTML view otherwise
        self._loaded = False
        self._pending = self._target(topic, anchor)
        self._text = ""
        self._watch: wx.CallLater | None = None  # the engine's start, watched; stopped on destroy
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        backend = _webview_backend()
        if backend is not None:
            self._web(backend)
        if self.view is None:
            self._classic()
        self.show(topic, anchor)

    def _classic(self) -> None:
        """Show :func:`page` in wx's simple HTML view (no browser engine, or it did not start)."""
        self.html = wx.html.HtmlWindow(self, style=wx.html.HW_SCROLLBAR_AUTO)
        size = self.GetFont().GetPointSize()
        self.html.SetStandardFonts(size + 1)
        self.html.Bind(wx.html.EVT_HTML_LINK_CLICKED, self._on_link)
        self.html.SetPage(page(self._dark))
        self.SendSizeEvent()

    def _on_close(self, _evt: wx.CloseEvent) -> None:
        """The window's X: hidden at once, then destroyed.

        Opened from a modal dialog, wx would otherwise leave it on screen until that dialog ends.
        """
        self._stop_watch()
        self.Hide()
        self.Destroy()

    def _stop_watch(self) -> None:
        """Stop the timer that watches the browser engine's start (it must not outlive the window)."""
        if self._watch is not None:
            self._watch.Stop()
            self._watch = None

    def _on_destroy(self, evt: wx.WindowDestroyEvent) -> None:
        """Stop the watch on the engine's start when the window is destroyed (also without a Close).

        The event bubbles up from the views, so only a top-level window counts; while the frame is being
        destroyed wx hands the handler a generic top-level proxy, not ``self``, hence no identity test.
        """
        evt.Skip()
        if evt.GetEventObject() is self or isinstance(evt.GetEventObject(), wx.TopLevelWindow):
            self._stop_watch()

    def _not_loaded(self) -> None:
        """The page never came (LOAD_WAIT_MS after the start, or an engine error): use the simple view."""
        self._watch = None
        if not self or self._loaded or self.view is None:
            return
        self.view.Destroy()
        self.view = None
        self._classic()
        wx.CallAfter(self._scroll, self._pending or "top")

    def _web(self, backend) -> None:
        """Create the browser engine's view with :func:`modern_page`.

        Links to other pages open in the web browser (none is ever followed in the help window). ``self.view``
        stays None when the engine fails to start.
        """
        import wx.html2 as webview

        try:
            html = modern_page(self._dark)
            view = webview.WebView.New(self, backend=backend)
        except Exception:  # noqa: BLE001 - the simple view instead
            return
        self.view = view
        self._text = re.sub(
            r"\s+", " ", re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", html, flags=re.S)
        )
        try:
            view.EnableAccessToDevTools(False)
        except Exception:  # noqa: BLE001 - not every engine has it
            pass
        view.Bind(webview.EVT_WEBVIEW_LOADED, self._on_loaded)
        view.Bind(webview.EVT_WEBVIEW_NAVIGATING, self._on_navigating)
        view.Bind(webview.EVT_WEBVIEW_NEWWINDOW, self._on_new_window)
        view.Bind(webview.EVT_WEBVIEW_ERROR, lambda e: (e.Skip(), wx.CallAfter(self._not_loaded)))
        view.SetPage(html, "")
        self._watch = wx.CallLater(LOAD_WAIT_MS, self._not_loaded)

    def text(self) -> str:
        """The page's text (for tests and checks): what the window shows, without its markup."""
        return self.html.ToText() if self.html is not None else self._text

    @staticmethod
    def _target(topic: str, anchor: str = "") -> str:
        """Where to go: the anchor when it has the form of one, else the section (unknown: the top)."""
        if anchor and ANCHOR.fullmatch(anchor):
            return anchor
        return topic if topic in TOPICS else "top"

    def show(self, topic: str, anchor: str = "") -> None:
        """Scroll to a section, or to an anchor within one, once the page is laid out; raise the window."""
        target = self._target(topic, anchor)
        if self.view is not None:
            if self._loaded:
                self._run(f"gtShow({json.dumps(target)})")
            else:
                self._pending = target
        else:
            wx.CallAfter(self._scroll, target)
        self.Show()
        self.Raise()

    def _scroll(self, target: str) -> None:
        """(simple view) Jump to the anchor."""
        if self and self.html is not None:  # closed (or switched to the browser view) before the call came
            self.html.ScrollToAnchor(target)

    def _on_loaded(self, evt) -> None:
        """(browser engine) The page is there: go to the section asked for meanwhile."""
        evt.Skip()
        if not self._loaded:
            self._loaded = True
            if self._watch is not None:  # it started: no need to fall back any more
                self._watch.Stop()
                self._watch = None
            if self._pending and self._pending != "top":
                self._run(f"gtShow({json.dumps(self._pending)})")

    def _run(self, script: str) -> None:
        """(browser engine) Run a script in the page without waiting for its result.

        ``RunScript`` waits in an event loop of its own, which hangs outside the main loop (a test) and runs
        the window's events nested inside the caller; ``RunScriptAsync`` returns at once.
        """
        if hasattr(self.view, "RunScriptAsync"):
            self.view.RunScriptAsync(script)
        else:
            wx.CallAfter(lambda: self and self.view.RunScript(script))

    def _on_navigating(self, evt) -> None:
        """(browser engine) A link to another page opens in the web browser, never in the help window.

        Links within the page are scrolled to by the page's own script.
        """
        url = evt.GetURL()
        if url.startswith(("http:", "https:", "mailto:", "file:")):
            evt.Veto()
            wx.LaunchDefaultBrowser(url)

    def _on_new_window(self, evt) -> None:
        """(browser engine) A link asking for a new window: the web browser."""
        wx.LaunchDefaultBrowser(evt.GetURL())

    def _on_link(self, evt) -> None:
        """(simple view) A link was clicked: a section within the page, or an outside page in the browser."""
        href = evt.GetLinkInfo().GetHref()
        if href.startswith("#"):
            self.html.ScrollToAnchor(href[1:])
        else:
            wx.LaunchDefaultBrowser(href)
