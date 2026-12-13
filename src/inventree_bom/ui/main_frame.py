"""The plugin window: BOM page (target search, diff table, upload) and Settings page."""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import wx
import wx.adv

from .. import instance
from .. import settings as st
from ..bom_model import build_lines, field_names
from ..diff import BomDiff, diff_bom
from ..inventree_api import InvenTreeClient, NotFoundError
from ..models import BoardPart, BomResult, PartInfo, ServerBomItem
from ..sync import StaleBomError, TargetBlockedError, UploadReport, apply, recheck
from . import colours
from . import viewmodel as vm
from .dialogs import ConfirmOverwriteDialog, LinkDialog, ReportDialog
from .dpi import clamp_to_display, px
from .icons import set_window_icon
from .settings_panel import SETTINGS_SAVE_LOCK, SettingsPanel
from .tabbook import HUE_BOM, HUE_CHANGE, HUE_OPEN, HUE_SETTINGS, TabBook
from .widgets import Badge, BannerPanel, PartSearchBox
from .worker import Runner

log = logging.getLogger("inventree_bom.ui")

# Row tints per status: (background, text) of the light variant; the list uses the current one (colours.py).
ROW_COLOURS = {vm.RowStatus[name]: pair for name, pair in colours.LIGHT.rows.items()}


@dataclass
class StartOptions:
    """How the window is started (the plugin passes none; dev tools and tests set the rest)."""

    parts_json: str | None = None  # read these BoardPart dicts instead of asking KiCad
    board_name: str | None = None  # title / last-target key in dev mode
    client_factory: Callable[..., Any] | None = None  # builds the API client (tests: a fake)
    parts: list[BoardPart] | None = None  # parts given directly (tests)
    autofocus: bool = True  # focus the assembly search when no target is chosen
    use_lock: bool = True  # one window per board (a lock file in the settings folder)


def load_parts_json(path: str) -> list[BoardPart]:
    """Read a JSON list of BoardPart dicts (the dev-mode substitute for KiCad)."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return [BoardPart(**d) for d in data]


class BomListCtrl(wx.ListCtrl):
    """Virtual report list that shows ``rows`` (DisplayRow objects) with status tints."""

    def __init__(self, parent: wx.Window) -> None:
        """Create the columns; fill it with :meth:`set_rows`."""
        super().__init__(parent, style=wx.LC_REPORT | wx.LC_VIRTUAL | wx.BORDER_SIMPLE)
        self.rows: list[vm.DisplayRow] = []
        widths = [px(w) for w in (104, 150, 200, 60, 180, 100, 190, 220)]
        for i, (title, w) in enumerate(zip(vm.COLUMNS, widths, strict=True)):
            fmt = wx.LIST_FORMAT_RIGHT if title == "Qty" else wx.LIST_FORMAT_LEFT
            self.InsertColumn(i, title, format=fmt, width=w)
        # The attributes must stay referenced: the list control only keeps raw pointers to them.
        self._attrs: dict[vm.RowStatus, wx.ItemAttr] = {}
        for name, (bg, fg) in colours.palette().rows.items():
            status = vm.RowStatus[name]
            attr = wx.ItemAttr()
            attr.SetBackgroundColour(wx.Colour(bg))
            attr.SetTextColour(wx.Colour(fg))
            self._attrs[status] = attr

    def set_rows(self, rows: list[vm.DisplayRow]) -> None:
        """Replace the rows and repaint."""
        self.rows = rows
        self.SetItemCount(len(rows))
        self.fit_columns()
        self.Refresh()

    def OnGetItemText(self, item: int, col: int) -> str:  # noqa: N802 - wx virtual-list hook
        """Text of one cell."""
        r = self.rows[item]
        return (r.status_text, r.ipn, r.name, r.qty, r.refs, r.value, r.footprint, r.note)[col]

    def OnGetItemAttr(self, item: int) -> wx.ItemAttr | None:  # noqa: N802 - wx virtual-list hook
        """Row colours by status."""
        return self._attrs.get(self.rows[item].status)

    def set_header(self, col: int, descending: bool | None) -> None:
        """Mark the sorted column with an arrow (``None`` clears every mark)."""
        for i, title in enumerate(vm.COLUMNS):
            c = self.GetColumn(i)
            mark = ""
            if descending is not None and i == col:
                mark = " ▼" if descending else " ▲"
            c.SetText(title + mark)
            self.SetColumn(i, c)

    # Upper limits (DIP) of the content-sized columns; Note takes the rest of the width.
    _CAPS = (130, 170, 200, 70, 200, 110, 210)

    def fit_columns(self) -> None:
        """Size every column but the last to its content (up to a cap); Note fills the free width."""
        pad = px(18)
        used = 0
        for col, cap in enumerate(self._CAPS):
            texts = [vm.COLUMNS[col] + "  \u25b2"] + [
                self.OnGetItemText(i, col) for i in range(len(self.rows))
            ]
            width = max(self.GetTextExtent(t).width for t in texts) + pad
            width = min(width, px(cap))
            self.SetColumnWidth(col, width)
            used += width
        # Leave room for a vertical scrollbar (the rows may need one): no horizontal bar for a few pixels.
        free = self.GetClientSize().width - used - wx.SystemSettings.GetMetric(wx.SYS_VSCROLL_X, self)
        self.SetColumnWidth(len(self._CAPS), max(free, px(200)))


class MainFrame(wx.Frame):
    """The plugin window. All slow calls run on :class:`Runner` threads; the frame only draws state."""

    def __init__(self, options: StartOptions | None = None, settings: st.Settings | None = None) -> None:
        """Build both pages (nothing is read yet: call :meth:`start`)."""
        self.options = options or StartOptions()
        self.settings = settings if settings is not None else st.load()
        self._closed = False
        self._pending = 0
        self._load_gen = 0
        self._token = ""
        self._client: Any = None
        self._client_sig: tuple | None = None
        self._runner = Runner(on_unexpected=self._on_unexpected)

        self.board_path: str | None = None
        self.board_name = self.options.board_name or ""
        self.parts: list[BoardPart] = []
        self.parts_read = False
        self.resolved: dict = {}
        self.manual_links: dict[str, PartInfo] = {}
        self.forced_refs: set[str] = set()  # designators the user put into this upload by hand (not saved)
        self.result: BomResult | None = None
        self.target: PartInfo | None = None
        self.server_bom: list[ServerBomItem] | None = None
        self.diff: BomDiff | None = None
        self.error: vm.UiError | None = None
        self.loading = ""
        self.all_rows: list[vm.DisplayRow] = []
        self.skipped_rows: list[vm.DisplayRow] = []  # board parts left out of the BOM (the Skipped view)
        self.view_rows: list[vm.DisplayRow] = []
        self.filter_mode = vm.FilterMode.ALL
        self.sort_col: int | None = 0  # attention first: unmatched, warnings, changes ... then the rest
        self.sort_desc = False
        self.uploading = False
        self.progress = vm.UploadProgress()
        self._cancel = threading.Event()
        self.last_report: UploadReport | None = None
        self.changing_target = False
        self._force_close = False  # close without asking (after the cancelled upload has ended)
        self.notice = ""  # a one-off message for the banner ("the BOM changed meanwhile")
        self._close_when_done = False  # the user closed the window during an upload: cancel, then close
        self._lock: instance.InstanceLock | None = None
        self._lock_key = ""
        self._help: Any = None  # the help window (one, reused and raised; ui/help.py)

        pos, size = self._initial_geometry()
        super().__init__(None, title=self._title(), pos=pos, size=size)
        self.SetMinSize((min(px(900), self.GetSize().width), min(px(600), self.GetSize().height)))
        set_window_icon(self)
        self._build()
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)
        if self.settings.win_maximised:
            self.Maximize()
        self._update_view()

    # -- construction -----------------------------------------------------------------------------------

    def _initial_geometry(self) -> tuple[wx.Point, wx.Size]:
        """Saved size and position, kept only when they still fit on a connected screen."""
        s = self.settings
        size = wx.Size(max(s.win_w or px(1180), px(900)), max(s.win_h or px(780), px(600)))
        pos = wx.DefaultPosition
        if s.win_x is not None and s.win_y is not None:
            if wx.Display.GetFromPoint(wx.Point(s.win_x + px(40), s.win_y + px(20))) != wx.NOT_FOUND:
                pos = wx.Point(s.win_x, s.win_y)
        return pos, clamp_to_display(size, pos)

    def _title(self) -> str:
        """Window title with the board's file name."""
        name = self.board_name or "no board"
        return f"InvenTree BOM Upload — {name}"

    def _build(self) -> None:
        """Create the top bar (Help), the notebook with the BOM and Settings pages and the F1 shortcut."""
        self.notebook = TabBook(self)
        self.bom_page = wx.Panel(self.notebook)
        self.settings_page = SettingsPanel(
            self.notebook, self._runner, lambda: self.settings, self._settings_saved, self._settings_dirty
        )
        self.notebook.AddPage(self.bom_page, "BOM", hue=HUE_BOM)
        self.notebook.AddPage(self.settings_page, "Settings", hue=HUE_SETTINGS)
        self._build_bom_page()
        # The top bar: the Help button on the right (F1 does the same).
        bar = wx.Panel(self)
        bar_sizer = wx.BoxSizer(wx.HORIZONTAL)
        bar_sizer.AddStretchSpacer(1)
        self.help_btn = wx.Button(bar, label="Help")
        self.help_btn.SetToolTip("Open the help at the page you are on (F1).")
        self.help_btn.Bind(wx.EVT_BUTTON, lambda _e: self.on_help())
        bar_sizer.Add(self.help_btn, 0, wx.ALL, px(6))
        bar.SetSizer(bar_sizer)
        self.top_bar = bar
        self._help_id = wx.NewIdRef()
        self.Bind(wx.EVT_MENU, lambda _e: self.on_help(), id=self._help_id)
        # Ctrl+PgUp / Ctrl+PgDn and Ctrl+Tab / Ctrl+Shift+Tab: the tab before / after, as with native tabs.
        prev_id, next_id = wx.NewIdRef(), wx.NewIdRef()
        self.Bind(wx.EVT_MENU, lambda _e: self.notebook.step(-1), id=prev_id)
        self.Bind(wx.EVT_MENU, lambda _e: self.notebook.step(1), id=next_id)
        self.SetAcceleratorTable(
            wx.AcceleratorTable(
                [
                    (wx.ACCEL_NORMAL, wx.WXK_F1, self._help_id),
                    (wx.ACCEL_CTRL, wx.WXK_PAGEUP, prev_id),
                    (wx.ACCEL_CTRL, wx.WXK_PAGEDOWN, next_id),
                    (wx.ACCEL_CTRL | wx.ACCEL_SHIFT, wx.WXK_TAB, prev_id),
                    (wx.ACCEL_CTRL, wx.WXK_TAB, next_id),
                ]
            )
        )
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(bar, 0, wx.EXPAND)
        sizer.Add(self.notebook.strip, 0, wx.EXPAND)
        sizer.Add(self.notebook, 1, wx.EXPAND)
        self.SetSizer(sizer)

    def _build_bom_page(self) -> None:
        """Lay out the BOM page top to bottom: target, banner, chips, table, details, bottom bar."""
        page = self.bom_page
        root = wx.BoxSizer(wx.VERTICAL)

        # 0. unsaved Settings edits: a hint with a way back (hidden while the Settings page is saved)
        self.unsaved_banner = BannerPanel(page, self._on_banner_action)
        root.Add(self.unsaved_banner, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, px(12))

        # 1. Target assembly card
        self.card = wx.Panel(page)
        self.card.SetBackgroundColour(wx.Colour(colours.palette().card))
        card_sizer = wx.BoxSizer(wx.VERTICAL)
        cap = wx.StaticText(self.card, label="TARGET ASSEMBLY IN INVENTREE")
        cap.SetForegroundColour(wx.Colour(colours.palette().grey))
        cap.SetFont(cap.GetFont().Smaller().Bold())
        # The caption row: the caption and, left-aligned next to it, the badges of the chosen assembly.
        top = wx.BoxSizer(wx.HORIZONTAL)
        top.Add(cap, 0, wx.ALIGN_CENTER_VERTICAL)
        self.change_badge = Badge(
            self.card,
            "Change…",
            HUE_CHANGE,
            "Search for another assembly (the current one stays until you pick).",
        )
        self.open_badge = Badge(
            self.card, "Open in InvenTree", HUE_OPEN, "Open this assembly's page in the web browser."
        )
        top.Add(self.change_badge, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, px(14))
        top.Add(self.open_badge, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, px(6))
        card_sizer.Add(top, 0, wx.LEFT | wx.TOP | wx.RIGHT, px(12))
        self.search_box = PartSearchBox(
            self.card,
            self._runner,
            lambda: self._search_fn("assemblies"),
            self.set_target,
            "Search InvenTree assemblies (IPN, name, description)…",
            what="assemblies",
        )
        card_sizer.Add(self.search_box, 0, wx.EXPAND | wx.ALL, px(12))
        self.keep_link = wx.adv.HyperlinkCtrl(self.card, label="Keep the current assembly", url="")
        card_sizer.Add(self.keep_link, 0, wx.LEFT | wx.BOTTOM, px(12))
        self.chosen = wx.Panel(self.card)
        self.chosen.SetBackgroundColour(self.card.GetBackgroundColour())
        ch = wx.BoxSizer(wx.HORIZONTAL)
        self.chosen_title = wx.StaticText(self.chosen, label="")
        f = self.chosen_title.GetFont().Bold()
        f.SetPointSize(f.GetPointSize() + 2)
        self.chosen_title.SetFont(f)
        self.chosen_desc = wx.StaticText(self.chosen, label="", style=wx.ST_ELLIPSIZE_END)
        self.chosen_desc.SetForegroundColour(wx.Colour(colours.palette().grey))
        ch.Add(self.chosen_title, 0, wx.ALIGN_CENTER_VERTICAL)
        ch.Add(self.chosen_desc, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, px(14))
        self.chosen.SetSizer(ch)
        card_sizer.Add(self.chosen, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.TOP, px(12))
        self.card.SetSizer(card_sizer)
        root.Add(self.card, 0, wx.EXPAND | wx.ALL, px(12))

        # 2. banner
        self.banner = BannerPanel(page, self._on_banner_action)
        root.Add(self.banner, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, px(12))

        # 3. chips and filters
        chips = wx.BoxSizer(wx.HORIZONTAL)
        self.summary = wx.StaticText(page, label="")
        chips.Add(self.summary, 1, wx.ALIGN_CENTER_VERTICAL)
        self.filter_btns: dict[vm.FilterMode, wx.ToggleButton] = {}
        for mode in vm.FilterMode:
            btn = wx.ToggleButton(page, label=mode.value)
            btn.Bind(wx.EVT_TOGGLEBUTTON, lambda _e, m=mode: self._set_filter(m))
            self.filter_btns[mode] = btn
            chips.Add(btn, 0, wx.LEFT, px(6))
        root.Add(chips, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, px(12))

        # 4. table (or the empty-state message)
        self.list = BomListCtrl(page)
        self.empty = wx.Panel(page, style=wx.BORDER_SIMPLE)
        es = wx.BoxSizer(wx.VERTICAL)
        self.empty_text = wx.StaticText(self.empty, label="", style=wx.ALIGN_CENTRE_HORIZONTAL)
        self.empty_text.SetForegroundColour(wx.Colour(colours.palette().grey))
        es.AddStretchSpacer(1)
        es.Add(self.empty_text, 0, wx.ALIGN_CENTER)
        es.AddStretchSpacer(1)
        self.empty.SetSizer(es)
        root.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, px(12))
        root.Add(self.empty, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, px(12))
        self.list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_row_selected)
        self.list.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._on_row_selected)
        self.list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda _e: self.link_selected())
        self.list.Bind(wx.EVT_LIST_COL_CLICK, self._on_col_click)
        # Right click, the menu key and Shift+F10 all arrive as EVT_CONTEXT_MENU.
        self.list.Bind(wx.EVT_CONTEXT_MENU, self._on_context_menu)
        self.list.Bind(wx.EVT_SIZE, self._on_list_size)

        # details pane with the link buttons
        det = wx.BoxSizer(wx.HORIZONTAL)
        self.details = wx.TextCtrl(
            page, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.BORDER_SIMPLE, size=(-1, px(100))
        )
        self.details.SetBackgroundColour(wx.Colour(colours.palette().details_bg))
        det.Add(self.details, 1, wx.EXPAND)
        side = wx.BoxSizer(wx.VERTICAL)
        self.link_btn = wx.Button(page, label="Link part…")
        self.unlink_btn = wx.Button(page, label="Unlink")
        self.link_btn.Bind(wx.EVT_BUTTON, lambda _e: self.link_selected())
        self.unlink_btn.Bind(wx.EVT_BUTTON, lambda _e: self.unlink_selected())
        side.Add(self.link_btn, 0, wx.EXPAND)
        side.Add(self.unlink_btn, 0, wx.EXPAND | wx.TOP, px(6))
        det.Add(side, 0, wx.LEFT, px(8))
        root.Add(det, 0, wx.EXPAND | wx.ALL, px(12))

        # 5. bottom bar
        bar = wx.BoxSizer(wx.HORIZONTAL)
        self.refresh_btn = wx.Button(page, label="Refresh from board")
        self.csv_btn = wx.Button(page, label="Copy BOM as CSV")
        self.refresh_btn.Bind(wx.EVT_BUTTON, lambda _e: self.reload())
        self.csv_btn.Bind(wx.EVT_BUTTON, lambda _e: self.copy_csv())
        bar.Add(self.refresh_btn, 0, wx.RIGHT, px(8))
        bar.Add(self.csv_btn, 0, wx.RIGHT, px(16))
        self.status_text = wx.StaticText(page, label="", style=wx.ST_ELLIPSIZE_END)
        self.status_text.SetForegroundColour(wx.Colour(colours.palette().grey))
        bar.Add(self.status_text, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, px(10))
        self.gauge = wx.Gauge(page, range=100, size=(px(180), px(16)))
        bar.Add(self.gauge, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, px(10))
        self.cancel_btn = wx.Button(page, label="Cancel upload")
        self.cancel_btn.Bind(wx.EVT_BUTTON, lambda _e: self._cancel_upload())
        bar.Add(self.cancel_btn, 0, wx.RIGHT, px(8))
        # The button sits in a panel of its own: on Windows a DISABLED button gets no mouse events, so its
        # own tooltip never shows, while the panel around it still does. The tooltip (the reason it is off,
        # or what it will do) is set on both (see _update_buttons).
        self.primary_wrap = wx.Panel(page)
        self.primary = wx.Button(self.primary_wrap, label="Upload BOM", size=(px(170), px(36)))
        self.primary.SetFont(self.primary.GetFont().Bold())
        self.primary.Bind(wx.EVT_BUTTON, lambda _e: self.on_primary())
        wrap_sizer = wx.BoxSizer(wx.VERTICAL)
        wrap_sizer.Add(self.primary, 0)
        self.primary_wrap.SetSizer(wrap_sizer)
        bar.Add(self.primary_wrap, 0)
        root.Add(bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, px(12))
        page.SetSizer(root)

        self.change_badge.Bind(wx.EVT_BUTTON, lambda _e: self.begin_change_target())
        self.keep_link.Bind(wx.adv.EVT_HYPERLINK, lambda _e: self.end_change_target())
        self.open_badge.Bind(wx.EVT_BUTTON, lambda _e: self.open_in_inventree())

    # -- plumbing ---------------------------------------------------------------------------------------

    @property
    def idle(self) -> bool:
        """True when no background job is running (used by tests and the screenshot tool)."""
        return self._pending == 0 and not self.uploading

    def _job(
        self,
        fn: Callable[[], Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[BaseException], None] | None = None,
        critical: bool = False,
    ) -> None:
        """Run ``fn`` on a worker; keep the pending counter that :attr:`idle` reports.

        ``critical`` marks an upload: the process must wait for it instead of being killed at exit.
        """
        self._pending += 1

        def done(res: Any) -> None:
            """Result arrived on the GUI thread."""
            self._pending -= 1
            on_done(res)

        def failed(exc: BaseException) -> None:
            """Failure arrived on the GUI thread."""
            self._pending -= 1
            (on_error or self._show_error)(exc)

        self._runner.run(fn, done, failed, critical=critical)

    def _show_error(self, exc: BaseException) -> None:
        """Put an exception from a worker into the banner."""
        log.warning("error shown in the banner: %r", exc)
        self.loading = ""
        self.error = vm.classify_error(exc)
        if self.result is None and self.parts_read:
            # InvenTree could not be asked: still show what the board holds, grouped by the ID field.
            s = self.settings
            self.all_rows = vm.unchecked_rows(self.parts, s.id_field, s.include_dnp, s.compress_references)
        self._update_view()

    def _on_unexpected(self, exc: BaseException) -> None:
        """A UI callback raised: show it instead of crashing."""
        self.loading = ""
        was_uploading = self.uploading
        self.uploading = False
        self.error = vm.classify_error(exc)
        self._update_view()
        if was_uploading and self._close_when_done:
            self._finish_close()

    @property
    def block(self) -> vm.Block | None:
        """Why the upload cannot run right now (board or target problem), or None."""
        return vm.blocking_problem(self.result, self.target, self.diff)

    def _configured(self) -> bool:
        """True when a server address and a token are available."""
        return bool(self.settings.server_url and self._token)

    def _ensure_client(self) -> Any:
        """The API client for the current settings (rebuilt when address, token, TLS or timeout changed)."""
        if not self._configured():
            self._client, self._client_sig = None, None
            return None
        s = self.settings
        sig = (s.server_url, self._token, s.verify_tls, s.timeout_s)
        if sig != self._client_sig:
            factory = self.options.client_factory or InvenTreeClient
            try:
                self._client = factory(
                    s.server_url, self._token, verify_tls=s.verify_tls, timeout=s.timeout_s
                )
            except Exception as exc:  # noqa: BLE001 - an invalid address is shown, not raised
                self._client, self._client_sig = None, None
                self.error = vm.UiError("server", f"The server address is not usable: {exc}")
                return None
            self._client_sig = sig
        return self._client

    def _search_fn(self, kind: str) -> Callable[[str], list[PartInfo]] | None:
        """The client's search method for ``assemblies`` or ``components`` (None before set-up)."""
        client = self._ensure_client()
        if client is None:
            return None
        return client.search_assemblies if kind == "assemblies" else client.search_components

    @property
    def board_key(self) -> str:
        """Key for the remembered target: the board file, or the dev-mode name."""
        return self.board_path or self.board_name or "board"

    @property
    def ignored_refs(self) -> frozenset[str]:
        """The designators ignored for this board (stored in settings.json)."""
        return self.settings.get_ignored(self.board_key)

    def _dev_mode(self) -> bool:
        """True when the parts come from a file or the options instead of KiCad."""
        return bool(self.options.parts_json or self.options.parts is not None)

    # -- loading pipeline -------------------------------------------------------------------------------

    def start(self) -> None:
        """Begin: load the token, read the board, resolve its parts, load the remembered assembly."""
        self._load_gen += 1
        gen = self._load_gen
        self.error = None
        self._set_reading_text()
        if not self.settings.server_url:
            self._token = ""
            self.notebook.SetSelection(1)
            self.settings_page.set_first_run(True)
        self._update_view()
        url = self.settings.server_url

        def token() -> str:
            """Worker: the stored token (may touch the OS credential store)."""
            return (st.get_token(url) or "") if url else ""

        def got(tok: str) -> None:
            """Token known: continue with the board."""
            if gen != self._load_gen:
                return
            self._token = tok
            if url and not tok:
                self.notebook.SetSelection(1)
                self.settings_page.set_first_run(True)
            self._read_board()

        def failed(exc: BaseException) -> None:
            """The credential store failed: go on without a token."""
            log.warning("could not read the token: %r", exc)
            if gen == self._load_gen:
                self._token = ""
                self._read_board()

        self._job(token, got, failed)

    def _set_reading_text(self) -> None:
        """The first loading message."""
        self.loading = "Reading board…" if self._dev_mode() else "Reading board from KiCad…"

    def reload(self) -> None:
        """Refresh from board: read KiCad again, resolve again, reload the target's BOM."""
        if self.uploading:
            return
        self._load_gen += 1
        self.error = None
        self.notice = ""
        self._read_board()

    def _read_board(self) -> None:
        """Step 1: the board's footprints."""
        gen = self._load_gen
        self._set_reading_text()
        self._update_view()
        opts = self.options

        def read() -> tuple[str | None, list[BoardPart]]:
            """Worker: KiCad's IPC API, or the dev-mode file."""
            if opts.parts is not None:
                return None, list(opts.parts)
            if opts.parts_json:
                return None, load_parts_json(opts.parts_json)
            from .. import kicad_reader

            kicad = kicad_reader.connect()
            return kicad_reader.when_ready(kicad_reader.read_board, kicad)

        self._job(read, lambda res: self._board_read(gen, res), lambda exc: self._load_failed(gen, exc))

    def _board_read(self, gen: int, res: tuple[str | None, list[BoardPart]]) -> None:
        """Board read: remember it, name the window, go on to the part lookup."""
        if gen != self._load_gen:
            return
        path, parts = res
        self.board_path, self.parts, self.parts_read = path, parts, True
        # A hand-made inclusion survives a refresh only while its part is still on the board.
        self.forced_refs &= {p.ref for p in parts}
        if path:
            self.board_name = os.path.basename(path)
        elif not self.board_name:
            self.board_name = "untitled board"
        self.SetTitle(self._title())
        if not self._take_lock():
            return
        self.settings_page.set_field_names(field_names(parts))
        self._resolve_step()

    def _take_lock(self) -> bool:
        """One window per board: take the lock file, or tell the user and close if another window holds it."""
        if not self.options.use_lock or (self._lock is not None and self._lock_key == self.board_key):
            return True
        if self._lock is not None:
            self._lock.release()
            self._lock = None
        got = instance.acquire(self.board_key)
        if isinstance(got, int):
            text = (
                f"InvenTree BOM Upload is already open for this board (process {got}). Use that window; two "
                "windows for one board could overwrite each other's uploads."
            )
            self.loading = ""
            self.error = vm.UiError("other", text)
            self._update_view()
            wx.CallAfter(self._tell_and_close, text)
            return False
        self._lock, self._lock_key = got, self.board_key
        return True

    def _notify(self, text: str) -> None:
        """Show a message box (a method of its own so tests can capture it)."""
        wx.MessageBox(text, "InvenTree BOM Upload", wx.OK | wx.ICON_INFORMATION, self)

    def _tell_and_close(self, text: str) -> None:
        """Tell the user why this second window closes, then close it."""
        if self._closed or not self:
            return
        self._notify(text)
        self.Close()

    def _release_lock(self) -> None:
        """Give the board's lock file back."""
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    def _board_keys(self) -> list[str]:
        """Distinct non-blank values of the ID field over every part on the board."""
        wanted = self.settings.id_field.strip().lower()
        keys: dict[str, None] = {}
        for p in self.parts:
            for name, value in p.fields.items():
                if name.strip().lower() == wanted and (value or "").strip():
                    keys[value.strip()] = None
        return list(keys)

    def _resolve_step(self) -> None:
        """Step 2: look the board's IDs up in InvenTree."""
        gen = self._load_gen
        client = self._ensure_client()
        if client is None:
            self.loading = ""
            self.resolved = {}
            self._rebuild()
            return
        keys = self._board_keys()
        self.loading = f"Looking up {len(keys)} part IDs in InvenTree…" if keys else ""
        self._update_view()

        def lookup() -> dict:
            """Worker: batch lookup of the IDs."""
            return client.resolve(keys) if keys else {}

        self._job(lookup, lambda res: self._resolved(gen, res), lambda exc: self._load_failed(gen, exc))

    def _load_failed(self, gen: int, exc: BaseException) -> None:
        """A load step failed (only the newest load may show an error)."""
        if gen == self._load_gen:
            self._show_error(exc)

    def _resolved(self, gen: int, res: dict) -> None:
        """IDs resolved: build the lines, then fetch the remembered assembly (or the current one)."""
        if gen != self._load_gen:
            return
        self.resolved = res
        self.loading = ""
        self._rebuild(update=False)
        pk = self.target.pk if self.target else self.settings.get_last_target(self.board_key)
        if pk is None:
            self._update_view()
            self._maybe_focus_search()
            return
        self.loading = "Loading the assembly’s BOM…"
        self._update_view()
        client = self._ensure_client()

        def fetch() -> tuple[PartInfo, list[ServerBomItem]]:
            """Worker: the assembly and its BOM lines."""
            return client.get_part(pk), client.get_bom(pk)

        self._job(fetch, lambda r: self._target_loaded(gen, r), lambda exc: self._target_failed(gen, exc))

    def _target_failed(self, gen: int, exc: BaseException) -> None:
        """The remembered assembly could not be loaded (gone: forget it quietly)."""
        if gen != self._load_gen:
            return
        if isinstance(exc, NotFoundError):
            self.target, self.server_bom, self.diff = None, None, None
            self.loading = ""
            self._rebuild()
            self._maybe_focus_search()
        else:
            self._show_error(exc)

    def _target_loaded(self, gen: int, res: tuple[PartInfo, list[ServerBomItem]]) -> None:
        """Assembly and BOM arrived."""
        if gen != self._load_gen:
            return
        self.target, self.server_bom = res
        self.loading = ""
        self.changing_target = False
        self.notice = ""
        self._rebuild()

    def _maybe_focus_search(self) -> None:
        """No assembly chosen yet: put the cursor into the search so the list of assemblies opens."""
        if (
            self.options.autofocus
            and self.target is None
            and self._configured()
            and self.notebook.GetSelection() == 0
        ):
            self.search_box.focus()

    # -- target -----------------------------------------------------------------------------------------

    def set_target(self, part: PartInfo) -> None:
        """The user chose an assembly: remember it for this board and load its BOM."""
        if self.uploading:
            return
        self.notice = ""
        self.target = part
        self.server_bom, self.diff = None, None
        self.changing_target = False
        self.search_box.reset()
        self.settings.set_last_target(self.board_key, part.pk)
        snapshot = self.settings
        self._runner.run(lambda: st.save(snapshot), None, lambda e: log.warning("could not save: %r", e))
        self.loading = "Loading the assembly’s BOM…"
        self._rebuild()
        gen = self._load_gen
        client = self._ensure_client()

        def fetch() -> list[ServerBomItem]:
            """Worker: the assembly's BOM lines."""
            return client.get_bom(part.pk)

        def done(bom: list[ServerBomItem]) -> None:
            """BOM arrived (ignored when the user picked another assembly meanwhile)."""
            if gen == self._load_gen and self.target is not None and self.target.pk == part.pk:
                self.server_bom = bom
                self.loading = ""
                self._rebuild()

        self._job(fetch, done, lambda exc: self._load_failed(gen, exc))

    def begin_change_target(self) -> None:
        """Show the search field again (the current assembly stays until a new one is picked)."""
        if self.uploading:
            return
        self.changing_target = True
        self._update_view()
        self.search_box.focus()

    def end_change_target(self) -> None:
        """Back to the card without changing the assembly."""
        self.search_box.reset()
        self.changing_target = False
        self._update_view()

    def open_in_inventree(self) -> None:
        """Open the assembly's page in the browser."""
        if self.target is not None:
            wx.LaunchDefaultBrowser(vm.part_web_url(self.settings.server_url, self.target.pk))

    # -- model -> view ----------------------------------------------------------------------------------

    def _rebuild(self, update: bool = True) -> None:
        """Re-run the grouping and the comparison from what is in memory (no network)."""
        s = self.settings
        if self.parts_read and self._configured():
            self.result = build_lines(
                self.parts,
                s.id_field,
                self.resolved,
                include_dnp=s.include_dnp,
                manual_links=self.manual_links,
                force_include=frozenset(self.forced_refs),
                ignore=self.ignored_refs,
            )
        else:
            self.result = None
        self.diff = None
        if self.result is not None and self.target is not None and self.server_bom is not None:
            self.diff = diff_bom(
                self.server_bom, self.result.lines, self.target.pk, compress=s.compress_references
            )
        self.all_rows = vm.build_rows(self.result, self.diff, s.compress_references)
        self.skipped_rows = vm.skipped_rows(self.result)
        if update:
            self._update_view()

    def _apply_view_rows(self) -> None:
        """Filter and sort ``all_rows`` into ``view_rows`` and load them into the list."""
        rows = vm.filter_rows(self._filter_source(self.filter_mode), self.filter_mode)
        if self.sort_col is not None:
            rows = vm.sort_rows(rows, self.sort_col, self.sort_desc)
        self.view_rows = rows
        self.list.set_rows(rows)
        self.list.set_header(self.sort_col or 0, self.sort_desc if self.sort_col is not None else None)

    def _filter_source(self, mode: vm.FilterMode) -> list[vm.DisplayRow]:
        """The rows a filter works on: the table's rows, plus the left-out parts for the Skipped view."""
        return self.all_rows + self.skipped_rows if mode is vm.FilterMode.SKIPPED else self.all_rows

    def _update_view(self) -> None:
        """Redraw everything that depends on the state."""
        if self._closed:
            return
        self.Freeze()
        try:
            self._update_card()
            self._update_unsaved_banner()
            self._update_banner()
            self._update_chips()
            self._apply_view_rows()
            self._update_empty()
            self._update_details()
            self._update_buttons()
            self.card.Layout()
            self.bom_page.Layout()
        finally:
            self.Thaw()

    def _update_card(self) -> None:
        """Search field or the chosen-assembly card."""
        t = self.target
        show_search = t is None or self.changing_target
        self.search_box.Show(show_search)
        self.keep_link.Show(show_search and t is not None)
        self.chosen.Show(not show_search)
        self.change_badge.Show(not show_search)
        self.open_badge.Show(not show_search)
        if t is not None:
            rev = f" · Rev {t.revision}" if t.revision else ""
            self.chosen_title.SetLabel(f"▶ {t.ipn or '(no IPN)'} · {t.name}{rev} (pk {t.pk})")
            self.chosen_desc.SetLabel(t.description or "")
            # Measure with the (bold) font ourselves: the control's cached best size can be too narrow.
            width = self.chosen_title.GetTextExtent(self.chosen_title.GetLabel()).width + px(8)
            self.chosen_title.SetMinSize((width, -1))
            self.chosen.Layout()
        self.card.Layout()

    def _update_banner(self) -> None:
        """Status banner from the view-model."""
        b = vm.banner_for(
            error=self.error,
            configured=self._configured()
            or (not self.parts_read and bool(self.loading) and bool(self.settings.server_url)),
            loading=self.loading,
            target_label=vm.short_name(self.target) if self.target else "",
            diff=self.diff,
            line_count=len(self.result.lines) if self.result else 0,
            block=self.block,
            notice=self.notice,
            warnings=tuple(self.result.warnings) if self.result else (),
            unmatched_parts=sum(u.quantity for u in self.result.unmatched) if self.result else 0,
            explained_removed=(
                len(vm.removed_explanations(self.diff, self.result.skipped))
                if self.result and self.diff
                else 0
            ),
        )
        if b is None:
            self.banner.clear()
        else:
            self.banner.show_banner(b.kind, b.text, b.actions)

    def _update_chips(self) -> None:
        """Summary line and the four filter toggles with their counts."""
        counts = {
            vm.FilterMode.ALL: len(self.all_rows),
            vm.FilterMode.PROBLEMS: sum(1 for r in self.all_rows if r.is_problem),
            vm.FilterMode.CHANGES: sum(1 for r in self.all_rows if r.is_change),
            vm.FilterMode.SKIPPED: len(
                vm.filter_rows(self._filter_source(vm.FilterMode.SKIPPED), vm.FilterMode.SKIPPED)
            ),
        }
        if (self.filter_mode is vm.FilterMode.CHANGES and self.diff is None) or (
            self.filter_mode is vm.FilterMode.SKIPPED and not counts[vm.FilterMode.SKIPPED]
        ):
            self.filter_mode = vm.FilterMode.ALL
        self.summary.SetLabel(vm.summary_text(self.result, len(self.parts)))
        for mode, btn in self.filter_btns.items():
            btn.SetLabel(f"{mode.value} ({counts[mode]})")
            btn.SetValue(mode is self.filter_mode)
            # "Changes" means a comparison with an assembly's BOM: not available without one; "Skipped" needs
            # something left out.
            if mode is vm.FilterMode.SKIPPED:
                btn.Enable(bool(counts[mode]))
            else:
                btn.Enable(
                    bool(self.all_rows) and (mode is not vm.FilterMode.CHANGES or self.diff is not None)
                )

    def _update_empty(self) -> None:
        """Swap the table for a message when there is nothing to list."""
        if self.view_rows:
            msg = ""
        elif self.loading:
            msg = self.loading
        elif self.error is not None:
            msg = "Nothing to show until the problem above is fixed."
        elif not self._configured():
            msg = (
                "Set the InvenTree server address and token in Settings.\n"
                "The board's parts appear here afterwards."
            )
        elif self.all_rows:
            msg = f"No rows in the “{self.filter_mode.value}” view."
        elif self.parts_read:
            msg = "The board has no parts for the BOM."
        else:
            msg = ""
        show_empty = bool(msg)
        self.empty_text.SetLabel(msg)
        self.list.Show(not show_empty)
        self.empty.Show(show_empty)
        self.empty.Layout()

    def _selected_row(self) -> vm.DisplayRow | None:
        """The highlighted table row."""
        i = self.list.GetFirstSelected()
        return self.view_rows[i] if 0 <= i < len(self.view_rows) else None

    def _update_details(self) -> None:
        """Text of the details pane and the state of Link / Unlink."""
        row = self._selected_row()
        if row is None:
            text = (
                "Select a row to see the details: all designators, warnings and what an upload would change."
            )
            if self.result is not None and self.result.errors:
                text += "\n\nThe upload is blocked until the board is fixed:\n"
                text += "\n".join(f"✗ {e}" for e in self.result.errors)
            elif self.result is not None and self.result.warnings:
                text += "\n\nBoard warnings:\n" + "\n".join(f"⚠ {w}" for w in self.result.warnings)
        else:
            text = "\n".join(row.details)
        self.details.ChangeValue(text)
        linking = self.settings.link_unmatched_by_search and self._configured()
        can_link = row is not None and row.kind is vm.RowKind.UNMATCHED and linking and not self.uploading
        self.link_btn.Enable(can_link)
        self.unlink_btn.Enable(row is not None and row.linked and not self.uploading)
        if not self.settings.link_unmatched_by_search:
            self.link_btn.SetToolTip(
                "Turn on “Link unmatched parts by search” in Settings to pick a part by hand."
            )
        elif row is None or row.kind is not vm.RowKind.UNMATCHED:
            self.link_btn.SetToolTip("Select an unmatched row first.")
        else:
            self.link_btn.SetToolTip("Pick the InvenTree part for this board line (this upload only).")

    def _update_buttons(self) -> None:
        """Primary button, progress widgets and the bottom status line."""
        state = vm.primary_button(
            busy=bool(self.loading) or self._pending > 0,
            uploading=self.uploading,
            has_result=self.result is not None,
            has_target=self.target is not None,
            diff=self.diff,
            has_error=self.error is not None,
            blocked=self.block.text if self.block else "",
            configured=self._configured(),
            loading_text=self.loading,
            error_text=self.error.message if self.error else "",
            target_label=vm.short_name(self.target) if self.target else "",
            unsaved=bool(self.settings_page.dirty_fields()),
        )
        self.primary.SetLabel(state.label)
        self.primary.Enable(state.enabled)
        self.primary.SetToolTip(state.tooltip)
        self.primary_wrap.SetToolTip(state.tooltip)  # the one that shows while the button is disabled
        self.primary.SetForegroundColour(
            wx.Colour(colours.palette().warn_button) if state.warning else wx.NullColour
        )
        self.gauge.Show(self.uploading)
        self.cancel_btn.Show(self.uploading)
        self.refresh_btn.Enable(not self.uploading)
        # While an upload runs nothing may change the target, the board data or the client under it.
        self.search_box.Enable(not self.uploading)
        self.change_badge.Enable(not self.uploading)
        self.keep_link.Enable(not self.uploading)
        self.settings_page.set_locked(self.uploading)
        self.csv_btn.Enable(bool(self.all_rows))
        # The status line also says why the button is off, so a keyboard user can read it without hovering.
        why = ""
        if not state.enabled and not self.uploading and not self.loading:
            why = f"{state.label.rstrip('…')} is off: {state.tooltip}"
        if self.uploading:
            self.gauge.SetValue(int(self.progress.fraction * 100))
            text = self.progress.text or "Uploading…"
        elif self.last_report is not None and not self.loading:
            text = f"Last upload: {self.last_report.summary()}"
            text += f" · {why}" if why else ""
        else:
            text = why
        self.status_text.SetLabel(text)
        self.status_text.SetToolTip(text)
        self.bom_page.Layout()

    # -- interaction ------------------------------------------------------------------------------------

    def _on_banner_action(self, action: str) -> None:
        """Banner buttons."""
        if action in ("settings", "settings_back"):
            self.notebook.SetSelection(1)
        elif action in ("retry", "refresh"):
            self.reload()
        elif action == "change":
            self.begin_change_target()

    def _on_char_hook(self, event: wx.KeyEvent) -> None:
        """Arrow / Enter / Esc go to the assembly search while it has the focus."""
        if self.search_box.IsShownOnScreen() and self.search_box.handle_key(event):
            return
        if event.GetKeyCode() == wx.WXK_ESCAPE and self.changing_target and self.search_box.has_focus():
            self.end_change_target()
            return
        event.Skip()

    def _set_filter(self, mode: vm.FilterMode) -> None:
        """One of the All / Problems / Changes / Skipped toggles."""
        self.filter_mode = mode
        self._update_view()

    def _on_col_click(self, event: wx.ListEvent) -> None:
        """Sort by the clicked column (a second click reverses)."""
        col = event.GetColumn()
        self.sort_desc = (not self.sort_desc) if self.sort_col == col else False
        self.sort_col = col
        self._update_view()

    def _on_row_selected(self, event: wx.ListEvent) -> None:
        """A row was (de)selected: refresh the details."""
        event.Skip()
        wx.CallAfter(self._update_details_safe)

    def _update_details_safe(self) -> None:
        """Details refresh that tolerates a closed window."""
        if not self._closed and self:
            self._update_details()

    def _on_list_size(self, event: wx.SizeEvent) -> None:
        """Keep the Note column filling the table."""
        event.Skip()
        wx.CallAfter(self._fit_columns)

    def _fit_columns(self) -> None:
        """Fit the last column (guarded: the window may be gone)."""
        if not self._closed and self:
            self.list.fit_columns()

    # -- context menu -----------------------------------------------------------------------------------

    def selected_rows(self) -> list[vm.DisplayRow]:
        """Every highlighted table row (the list allows several)."""
        rows = []
        i = self.list.GetFirstSelected()
        while i != -1:
            if 0 <= i < len(self.view_rows):
                rows.append(self.view_rows[i])
            i = self.list.GetNextSelected(i)
        return rows

    def build_context_menu(self, rows: list[vm.DisplayRow]) -> wx.Menu | None:
        """The context menu for ``rows`` (None when nothing is offered); items run :meth:`run_action`."""
        actions = vm.context_actions(
            rows,
            self.settings.link_unmatched_by_search and self._configured(),
            len(self.settings.ignored_parts.get(st.board_key(self.board_key), ())),
            self.filter_mode is vm.FilterMode.SKIPPED,
        )
        if not actions:
            return None
        menu = wx.Menu()
        for act in actions:
            if act.action == "copy" and menu.GetMenuItemCount():
                menu.AppendSeparator()
            item = menu.Append(wx.ID_ANY, act.label, act.hint)
            item.Enable(act.enabled and not (self.uploading and act.action != "copy"))
            menu.Bind(wx.EVT_MENU, lambda _e, a=act.action, r=rows: self.run_action(a, r), item)
        return menu

    def _on_context_menu(self, event: wx.ContextMenuEvent) -> None:
        """Right click or menu key on the table: select the row under the pointer, then pop the menu up."""
        pos = event.GetPosition()
        if pos == wx.DefaultPosition:  # the keyboard: at the focused / first selected row
            i = self.list.GetFirstSelected()
            if i == -1:
                return
            rect = self.list.GetItemRect(i)
            local = wx.Point(rect.x + px(20), rect.y + rect.height)
        else:
            local = self.list.ScreenToClient(pos)
            i, _flags = self.list.HitTest(local)
            if i == -1:
                return
            if not self.list.IsSelected(i):  # a click outside the selection selects just that row
                while (j := self.list.GetFirstSelected()) != -1:
                    self.list.Select(j, False)
                self.list.Select(i)
        menu = self.build_context_menu(self.selected_rows())
        if menu is not None:
            self.list.PopupMenu(menu, local)
            menu.Destroy()

    def run_action(self, action: str, rows: list[vm.DisplayRow]) -> None:
        """Do a context-menu action on ``rows``."""
        if action == "include":
            self.include_parts([r for row in rows for r in row.include_refs])
        elif action == "undo":
            self.uninclude_parts([r for row in rows for r in row.undo_refs])
        elif action == "link" and rows:
            self.link_selected()
        elif action == "ignore":
            self.ignore_parts([r for row in rows for r in row.ignore_refs])
        elif action == "unignore":
            self.unignore_parts([r for row in rows for r in row.unignore_refs])
        elif action == "clear_ignored":
            self.clear_ignored()
        elif action == "copy":
            self.copy_references(rows)

    def include_parts(self, refs: list[str]) -> None:
        """Take skipped board parts into this upload (this session only; KiCad is not changed)."""
        if self.uploading or not refs:
            return
        self.forced_refs |= set(refs)
        self._rebuild()

    def uninclude_parts(self, refs: list[str]) -> None:
        """Take parts that were included by hand out again."""
        if self.uploading or not refs:
            return
        self.forced_refs -= set(refs)
        self._rebuild()

    def ignore_parts(self, refs: list[str]) -> None:
        """Mark board parts as "no part in InvenTree": remembered for this board (KiCad is not changed)."""
        if self.uploading or not refs:
            return
        self.forced_refs -= set(refs)
        self._set_ignored(self.ignored_refs | set(refs))

    def unignore_parts(self, refs: list[str]) -> None:
        """Take the ignore mark off parts."""
        if self.uploading or not refs:
            return
        self._set_ignored(self.ignored_refs - set(refs))

    def clear_ignored(self) -> None:
        """Take the ignore mark off every part of this board."""
        if self.uploading:
            return
        self._set_ignored(frozenset())

    def _set_ignored(self, refs: frozenset[str]) -> None:
        """Store the board's ignored designators, show the effect at once and save in the background."""
        self.settings.set_ignored(self.board_key, refs)
        self._rebuild()
        self._save_settings_async()

    def _save_settings_async(self) -> None:
        """Write the SAVED settings (never the Settings page's half-typed fields) on a worker thread.

        The newest state at the time the worker runs is written, under the lock every settings write shares.
        """

        def work() -> None:
            """Worker: ``settings.json``."""
            with SETTINGS_SAVE_LOCK:
                st.save(self.settings)

        self._runner.run(work, None, lambda e: log.warning("could not save the ignored parts: %r", e))

    def copy_references(self, rows: list[vm.DisplayRow]) -> None:
        """Copy the designators of ``rows`` to the clipboard."""
        text = ", ".join(r.refs for r in rows if r.refs)
        if text and wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
            finally:
                wx.TheClipboard.Close()
            self.status_text.SetLabel(f"Copied {text if len(text) < 60 else text[:57] + '…'}")

    def link_selected(self) -> None:
        """Open the link dialog for the selected unmatched row (needs the setting on)."""
        row = self._selected_row()
        if (
            self.uploading
            or row is None
            or row.kind is not vm.RowKind.UNMATCHED
            or not self.settings.link_unmatched_by_search
        ):
            return
        heading = f"{row.refs}: {row.ipn if row.ipn != chr(0x2014) else 'no InvenTree ID'}"
        detail = f"{row.note}. Board value: {row.value or '-'}, footprint: {row.footprint or '-'}."
        dlg = LinkDialog(self, self._runner, lambda: self._search_fn("components"), heading, detail)
        try:
            if dlg.ShowModal() == wx.ID_OK and dlg.chosen is not None and row.group_id is not None:
                self.manual_links[row.group_id] = dlg.chosen
                self._rebuild()
        finally:
            dlg.Destroy()

    def unlink_selected(self) -> None:
        """Take back a hand-made link: every link to that InvenTree part goes."""
        row = self._selected_row()
        if self.uploading or row is None or not row.linked or row.part_pk is None:
            return
        self.manual_links = {k: v for k, v in self.manual_links.items() if v.pk != row.part_pk}
        self._rebuild()

    def copy_csv(self) -> None:
        """Copy the board's BOM as CSV to the clipboard."""
        text = vm.rows_to_csv(self.all_rows)
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
            finally:
                wx.TheClipboard.Close()
            n = len([r for r in self.all_rows if r.kind is not vm.RowKind.REMOVED])
            self.status_text.SetLabel(f"Copied {n} rows as CSV.")

    # -- upload -----------------------------------------------------------------------------------------

    def on_primary(self) -> None:
        """Upload (empty server BOM) or confirm and overwrite."""
        if self.diff is None or self.target is None or self.result is None or self.uploading or self.block:
            return
        if self.diff.is_empty_server:
            self._start_upload(False)
            return
        unmatched = sum(u.quantity for u in self.result.unmatched)
        s = self.settings
        # Both outcomes of "don't remove or reduce existing lines" are worked out now, so the dialog can show
        # either one without asking the server again.
        keep_diff = diff_bom(
            self.server_bom or [],
            self.result.lines,
            self.target.pk,
            compress=s.compress_references,
            keep_existing=True,
        )
        skipped = self.result.skipped
        forced = self.result.forced
        ignored = self.result.ignored
        plans = {
            False: vm.confirm_plan(self.diff, unmatched, skipped, forced, ignored),
            True: vm.confirm_plan(keep_diff, unmatched, skipped, forced, ignored),
        }
        warning, items = vm.confirm_warning(self.result, self.diff)
        show_keep = self.diff.at_risk > 0
        dlg = ConfirmOverwriteDialog(
            self,
            vm.short_name(self.target),
            plans,
            warning,
            items,
            show_keep=show_keep,
            keep_default=show_keep and bool(self.result.unmatched),
        )
        try:
            go = dlg.ShowModal() == wx.ID_OK
            keep = bool(dlg.keep_existing)
        finally:
            dlg.Destroy()
        if go:
            self._start_upload(keep)

    def _start_upload(self, keep_existing: bool) -> None:
        """Write the diff on a worker; progress and Cancel keep the window alive.

        The worker first fetches the assembly and its BOM again and compares them with what the user
        confirmed: if somebody changed the BOM meanwhile nothing is written (see :func:`recheck`).
        """
        client = self._ensure_client()
        target, result = self.target, self.result
        if client is None or target is None or self.diff is None or result is None:
            return
        s = self.settings
        compress = s.compress_references
        diff = (
            diff_bom(self.server_bom or [], result.lines, target.pk, compress=compress, keep_existing=True)
            if keep_existing
            else self.diff
        )
        self.uploading = True
        self.notice = ""
        self._cancel.clear()
        total = max(len(diff.added) + len(diff.changed) + len(diff.removed), 1)
        self.progress = vm.UploadProgress(0, total, "Starting…")
        self.error = None
        self._update_view()
        validate = s.validate_after_upload
        label = vm.short_name(target)

        def progress(done: int, total: int, text: str) -> None:
            """Worker thread: forward progress to the GUI thread."""
            self._runner.post(self._on_progress, done, total, text)

        def work() -> UploadReport:
            """Worker: re-check the server, then sync.apply with progress and cancel hooks."""
            fresh = recheck(
                client, target.pk, result.lines, diff, compress=compress, keep_existing=keep_existing
            )
            return apply(
                client,
                target.pk,
                fresh,
                validate=validate,
                progress=progress,
                cancel=self._cancel.is_set,
                bom_result=result,
                target_label=label,
            )

        self._job(work, self._upload_done, self._upload_failed, critical=True)

    def _on_progress(self, done: int, total: int, text: str) -> None:
        """GUI thread: update the gauge."""
        if self.uploading:
            self.progress = vm.UploadProgress(
                done, total, f"{done} of {total}: {text}", self._cancel.is_set()
            )
            self._update_buttons()

    def _cancel_upload(self) -> None:
        """The Cancel button: stop after the step that is running."""
        self._cancel.set()
        self.cancel_btn.Disable()
        self.status_text.SetLabel("Cancelling after the current step…")

    def _upload_failed(self, exc: BaseException) -> None:
        """The upload stopped before or outside the per-line errors: show why (nothing was written)."""
        self.uploading = False
        if self._close_when_done:
            self._finish_close()
            return
        if isinstance(exc, StaleBomError):
            # Someone else edited the BOM: show the new state and its differences, write nothing.
            self.target, self.server_bom = exc.part, exc.fresh_bom
            self.notice = "The InvenTree BOM changed since it was loaded: review the new differences."
            self._rebuild()
        elif isinstance(exc, TargetBlockedError):
            self.target = exc.part
            self._rebuild()
        else:
            self._show_error(exc)

    def _upload_done(self, report: UploadReport) -> None:
        """Upload finished: show the report, then reload the server's BOM to show the new state."""
        self.uploading = False
        if self._close_when_done:
            self._finish_close()
            return
        self.last_report = report
        self.cancel_btn.Enable()
        self._update_view()
        target = self.target
        dlg = ReportDialog(self, report, self.open_in_inventree if target else None)
        try:
            dlg.ShowModal()
        finally:
            dlg.Destroy()
        if self._closed or target is None:
            return
        self.loading = "Reloading the assembly’s BOM…"
        self._update_view()
        gen = self._load_gen
        client = self._ensure_client()

        def fetch() -> list[ServerBomItem]:
            """Worker: the BOM as it is now."""
            return client.get_bom(target.pk)

        def done(bom: list[ServerBomItem]) -> None:
            """New server state arrived."""
            if gen == self._load_gen and self.target is not None and self.target.pk == target.pk:
                self.server_bom = bom
                self.loading = ""
                self._rebuild()

        self._job(fetch, done, lambda exc: self._load_failed(gen, exc))

    def _finish_close(self) -> None:
        """The upload cancelled for closing has ended: close the window now (nothing else is shown)."""
        self._close_when_done = False
        self._force_close = True
        wx.CallAfter(self._close_now)

    def _close_now(self) -> None:
        """Close (deferred so the worker's callback has returned first)."""
        if not self._closed and self:
            self.Close()

    # -- settings ---------------------------------------------------------------------------------------

    def _settings_dirty(self, fields: list[str]) -> None:
        """The Settings page says which of its fields have edits that are not saved (empty: none)."""
        if not self._closed and hasattr(self, "unsaved_banner"):
            self._update_unsaved_banner()
            self._update_buttons()  # its tooltip mentions unsaved edits
            self.bom_page.Layout()

    def _update_unsaved_banner(self) -> None:
        """Show the BOM page's hint while the Settings page has unsaved edits, hide it otherwise."""
        fields = self.settings_page.dirty_fields()
        if fields:
            self.unsaved_banner.show_banner(
                "warn",
                f"Settings have unsaved changes ({', '.join(fields)}): this view does not use them yet. "
                "Save settings to apply.",
                ("settings_back",),
            )
        else:
            self.unsaved_banner.clear()

    def _settings_saved(self, old: st.Settings, new: st.Settings, typed: str | None) -> None:
        """The Settings page saved: adopt the values and refresh what depends on them."""
        was_configured = self._configured()
        for key, pk in self.settings.last_targets.items():
            new.last_targets.setdefault(key, pk)
        # Ignored parts only change in this window: its copy is the truth (a save in flight may be older).
        ignored_moved = new.ignored_parts != self.settings.ignored_parts
        new.ignored_parts = dict(self.settings.ignored_parts)
        self.settings = new
        if ignored_moved:
            self._save_settings_async()
        url_changed = new.server_url != old.server_url
        conn_changed = (new.verify_tls, new.timeout_s) != (old.verify_tls, old.timeout_s)
        if typed is not None:
            self._token = typed
        self.error = None
        if url_changed:
            self.target, self.server_bom, self.diff = None, None, None
            self.resolved = {}
            self.search_box.reset()
        if url_changed and typed is None:
            self.start()  # a different server: its token has to be read from the store first
            return
        if url_changed or typed is not None or conn_changed or new.id_field != old.id_field:
            self._load_gen += 1
            self._resolve_step()
        else:
            self._rebuild()
        if not was_configured and self._configured():
            self.settings_page.set_first_run(False)
            self.notebook.SetSelection(0)

    # -- help -------------------------------------------------------------------------------------------

    def on_help(self) -> None:
        """The Help button / F1: the help at the topic of the page shown (BOM or Settings)."""
        from .help import topic_of

        self.show_help(topic_of(self.notebook.GetPageText(self.notebook.GetSelection())))

    def show_help(self, topic: str, anchor: str = "") -> None:
        """The help at a section, or at an anchor within it (an (i) button next to a setting).

        One window, reused and raised. It is enabled first: a modal dialog that is open meanwhile (the
        overwrite confirmation) disabled the windows that existed when it opened, and a disabled help could
        neither scroll nor be read.
        """
        from .help import HelpWindow

        if self._help and self._help.IsShown():  # a closed one is hidden until wx deletes it
            self._help.show(topic, anchor)
        else:
            self._help = HelpWindow(self, topic, anchor)
        self._help.Enable(True)
        self._help.Raise()

    # -- closing ----------------------------------------------------------------------------------------

    def _on_close(self, event: wx.CloseEvent) -> None:
        """Save the geometry, stop callbacks and close.

        While an upload runs the window does not close at once: after a question the upload is cancelled (it
        stops after the current step, never half-way through a request) and the window closes when the
        worker is done, so no BOM line is left half written and nothing is shown in between.
        """
        if self.uploading and not self._force_close:
            if event.CanVeto():
                event.Veto()
                if not self._close_when_done and self._confirm_close_during_upload():
                    self._begin_cancel_and_close()
                return
            self._cancel.set()  # the session is ending: no time to wait for the step
        self._closed = True
        self._release_lock()
        self._runner.close()
        try:
            if not self.IsIconized():
                s = self.settings
                s.win_maximised = self.IsMaximized()
                if not s.win_maximised:
                    pos, size = self.GetPosition(), self.GetSize()
                    s.win_x, s.win_y, s.win_w, s.win_h = pos.x, pos.y, size.width, size.height
                st.save(s)
        except Exception:  # noqa: BLE001 - never block closing on a settings problem
            log.warning("could not save the window geometry", exc_info=True)
        event.Skip()

    def _confirm_close_during_upload(self) -> bool:
        """Ask whether to cancel the running upload and close (a method of its own so tests can answer)."""
        return (
            wx.MessageBox(
                "An upload is running. Cancel it after the current step and close?",
                "Upload running",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                self,
            )
            == wx.YES
        )

    def _begin_cancel_and_close(self) -> None:
        """Cancel the upload; the window closes by itself when the worker has finished."""
        self._close_when_done = True
        self._cancel.set()
        self.cancel_btn.Disable()
        self.progress = vm.UploadProgress(self.progress.done, self.progress.total, "Cancelling…", True)
        self.status_text.SetLabel("Cancelling… the window closes when the current step is done.")

    def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
        """Make sure nothing is delivered to a destroyed frame (the event bubbles up from children)."""
        if event.GetEventObject() is self:
            self._closed = True
            self._release_lock()
            self._runner.close()
        event.Skip()
