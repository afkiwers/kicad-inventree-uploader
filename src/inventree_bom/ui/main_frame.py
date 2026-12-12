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

from .. import settings as st
from ..bom_model import build_lines, field_names
from ..diff import BomDiff, diff_bom
from ..inventree_api import InvenTreeClient, NotFoundError
from ..models import BoardPart, BomResult, PartInfo, ServerBomItem
from ..sync import UploadReport, apply
from . import viewmodel as vm
from .dialogs import ConfirmOverwriteDialog, LinkDialog, ReportDialog
from .dpi import px
from .settings_panel import SettingsPanel
from .widgets import BannerPanel, PartSearchBox
from .worker import Runner

log = logging.getLogger("inventree_bom.ui")

GREY = wx.Colour(100, 100, 100)
# Row tints per status: (background, text).
ROW_COLOURS = {
    vm.RowStatus.ADDED: ("#DDF2DE", "#1B1B1B"),
    vm.RowStatus.CHANGED: ("#FFF1BD", "#1B1B1B"),
    vm.RowStatus.REMOVED: ("#F9D6DA", "#1B1B1B"),
    vm.RowStatus.UNMATCHED: ("#ECECEC", "#A8202F"),
    vm.RowStatus.ERROR: ("#F9D6DA", "#A8202F"),
    vm.RowStatus.WARNING: ("#FFF8E1", "#1B1B1B"),
    vm.RowStatus.UNCHECKED: ("#F2F2F2", "#707070"),
}


@dataclass
class StartOptions:
    """How the window is started (the plugin passes none; dev tools and tests set the rest)."""

    parts_json: str | None = None  # read these BoardPart dicts instead of asking KiCad
    board_name: str | None = None  # title / last-target key in dev mode
    client_factory: Callable[..., Any] | None = None  # builds the API client (tests: a fake)
    parts: list[BoardPart] | None = None  # parts given directly (tests)
    autofocus: bool = True  # focus the assembly search when no target is chosen


def load_parts_json(path: str) -> list[BoardPart]:
    """Read a JSON list of BoardPart dicts (the dev-mode substitute for KiCad)."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return [BoardPart(**d) for d in data]


class BomListCtrl(wx.ListCtrl):
    """Virtual report list that shows ``rows`` (DisplayRow objects) with status tints."""

    def __init__(self, parent: wx.Window) -> None:
        """Create the columns; fill it with :meth:`set_rows`."""
        super().__init__(parent, style=wx.LC_REPORT | wx.LC_VIRTUAL | wx.LC_SINGLE_SEL | wx.BORDER_SIMPLE)
        self.rows: list[vm.DisplayRow] = []
        widths = [px(w) for w in (104, 150, 200, 60, 180, 100, 190, 220)]
        for i, (title, w) in enumerate(zip(vm.COLUMNS, widths, strict=True)):
            fmt = wx.LIST_FORMAT_RIGHT if title == "Qty" else wx.LIST_FORMAT_LEFT
            self.InsertColumn(i, title, format=fmt, width=w)
        # The attributes must stay referenced: the list control only keeps raw pointers to them.
        self._attrs: dict[vm.RowStatus, wx.ItemAttr] = {}
        for status, (bg, fg) in ROW_COLOURS.items():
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
        free = self.GetClientSize().width - used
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
        self.result: BomResult | None = None
        self.target: PartInfo | None = None
        self.server_bom: list[ServerBomItem] | None = None
        self.diff: BomDiff | None = None
        self.error: vm.UiError | None = None
        self.loading = ""
        self.all_rows: list[vm.DisplayRow] = []
        self.view_rows: list[vm.DisplayRow] = []
        self.filter_mode = vm.FilterMode.ALL
        self.sort_col: int | None = 0  # attention first: unmatched, warnings, changes ... then the rest
        self.sort_desc = False
        self.uploading = False
        self.progress = vm.UploadProgress()
        self._cancel = threading.Event()
        self.last_report: UploadReport | None = None
        self.changing_target = False

        pos, size = self._initial_geometry()
        super().__init__(None, title=self._title(), pos=pos, size=size)
        self.SetMinSize((px(900), px(600)))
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
        return pos, size

    def _title(self) -> str:
        """Window title with the board's file name."""
        name = self.board_name or "no board"
        return f"InvenTree BOM Upload — {name}"

    def _build(self) -> None:
        """Create the notebook with the BOM and Settings pages."""
        self.notebook = wx.Notebook(self)
        self.bom_page = wx.Panel(self.notebook)
        self.settings_page = SettingsPanel(
            self.notebook, self._runner, lambda: self.settings, self._settings_saved
        )
        self.notebook.AddPage(self.bom_page, "BOM")
        self.notebook.AddPage(self.settings_page, "Settings")
        self._build_bom_page()
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.notebook, 1, wx.EXPAND)
        self.SetSizer(sizer)

    def _build_bom_page(self) -> None:
        """Lay out the BOM page top to bottom: target, banner, chips, table, details, bottom bar."""
        page = self.bom_page
        root = wx.BoxSizer(wx.VERTICAL)

        # 1. Target assembly card
        self.card = wx.Panel(page)
        self.card.SetBackgroundColour(wx.Colour("#F3F5F8"))
        card_sizer = wx.BoxSizer(wx.VERTICAL)
        cap = wx.StaticText(self.card, label="TARGET ASSEMBLY IN INVENTREE")
        cap.SetForegroundColour(GREY)
        cap.SetFont(cap.GetFont().Smaller().Bold())
        card_sizer.Add(cap, 0, wx.LEFT | wx.TOP | wx.RIGHT, px(12))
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
        self.chosen_desc.SetForegroundColour(GREY)
        self.change_link = wx.adv.HyperlinkCtrl(self.chosen, label="Change…", url="")
        self.open_link = wx.adv.HyperlinkCtrl(self.chosen, label="Open in InvenTree", url="")
        ch.Add(self.chosen_title, 0, wx.ALIGN_CENTER_VERTICAL)
        ch.Add(self.chosen_desc, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, px(14))
        ch.Add(self.change_link, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, px(14))
        ch.Add(self.open_link, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, px(18))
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
        self.empty_text.SetForegroundColour(GREY)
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
        self.list.Bind(wx.EVT_SIZE, self._on_list_size)

        # details pane with the link buttons
        det = wx.BoxSizer(wx.HORIZONTAL)
        self.details = wx.TextCtrl(
            page, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.BORDER_SIMPLE, size=(-1, px(100))
        )
        self.details.SetBackgroundColour(wx.Colour("#FAFAFA"))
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
        self.status_text = wx.StaticText(page, label="")
        self.status_text.SetForegroundColour(GREY)
        bar.Add(self.status_text, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, px(10))
        self.gauge = wx.Gauge(page, range=100, size=(px(180), px(16)))
        bar.Add(self.gauge, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, px(10))
        self.cancel_btn = wx.Button(page, label="Cancel upload")
        self.cancel_btn.Bind(wx.EVT_BUTTON, lambda _e: self._cancel_upload())
        bar.Add(self.cancel_btn, 0, wx.RIGHT, px(8))
        self.primary = wx.Button(page, label="Upload BOM", size=(px(170), px(36)))
        self.primary.SetFont(self.primary.GetFont().Bold())
        self.primary.Bind(wx.EVT_BUTTON, lambda _e: self.on_primary())
        bar.Add(self.primary, 0)
        root.Add(bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, px(12))
        page.SetSizer(root)

        self.change_link.Bind(wx.adv.EVT_HYPERLINK, lambda _e: self.begin_change_target())
        self.keep_link.Bind(wx.adv.EVT_HYPERLINK, lambda _e: self.end_change_target())
        self.open_link.Bind(wx.adv.EVT_HYPERLINK, lambda _e: self.open_in_inventree())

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
    ) -> None:
        """Run ``fn`` on a worker; keep the pending counter that :attr:`idle` reports."""
        self._pending += 1

        def done(res: Any) -> None:
            """Result arrived on the GUI thread."""
            self._pending -= 1
            on_done(res)

        def failed(exc: BaseException) -> None:
            """Failure arrived on the GUI thread."""
            self._pending -= 1
            (on_error or self._show_error)(exc)

        self._runner.run(fn, done, failed)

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
        self.uploading = False
        self.error = vm.classify_error(exc)
        self._update_view()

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
        self._load_gen += 1
        self.error = None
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
        if path:
            self.board_name = os.path.basename(path)
        elif not self.board_name:
            self.board_name = "untitled board"
        self.SetTitle(self._title())
        self.settings_page.set_field_names(field_names(parts))
        self._resolve_step()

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
            )
        else:
            self.result = None
        self.diff = None
        if self.result is not None and self.target is not None and self.server_bom is not None:
            self.diff = diff_bom(
                self.server_bom, self.result.lines, self.target.pk, compress=s.compress_references
            )
        self.all_rows = vm.build_rows(self.result, self.diff, s.compress_references)
        if update:
            self._update_view()

    def _apply_view_rows(self) -> None:
        """Filter and sort ``all_rows`` into ``view_rows`` and load them into the list."""
        rows = vm.filter_rows(self.all_rows, self.filter_mode)
        if self.sort_col is not None:
            rows = vm.sort_rows(rows, self.sort_col, self.sort_desc)
        self.view_rows = rows
        self.list.set_rows(rows)
        self.list.set_header(self.sort_col or 0, self.sort_desc if self.sort_col is not None else None)

    def _update_view(self) -> None:
        """Redraw everything that depends on the state."""
        if self._closed:
            return
        self.Freeze()
        try:
            self._update_card()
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
        )
        if b is None:
            self.banner.clear()
        else:
            self.banner.show_banner(b.kind, b.text, b.actions)

    def _update_chips(self) -> None:
        """Summary line and the three filter toggles with their counts."""
        if self.filter_mode is vm.FilterMode.CHANGES and self.diff is None:
            self.filter_mode = vm.FilterMode.ALL
        self.summary.SetLabel(vm.summary_text(self.result, len(self.parts)))
        counts = {
            vm.FilterMode.ALL: len(self.all_rows),
            vm.FilterMode.PROBLEMS: sum(1 for r in self.all_rows if r.is_problem),
            vm.FilterMode.CHANGES: sum(1 for r in self.all_rows if r.is_change),
        }
        for mode, btn in self.filter_btns.items():
            btn.SetLabel(f"{mode.value} ({counts[mode]})")
            btn.SetValue(mode is self.filter_mode)
            # "Changes" means a comparison with an assembly's BOM: not available without one.
            btn.Enable(bool(self.all_rows) and (mode is not vm.FilterMode.CHANGES or self.diff is not None))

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
        else:
            text = "\n".join(row.details)
        self.details.ChangeValue(text)
        linking = self.settings.link_unmatched_by_search and self._configured()
        can_link = row is not None and row.kind is vm.RowKind.UNMATCHED and linking
        self.link_btn.Enable(can_link)
        self.unlink_btn.Enable(row is not None and row.linked)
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
        )
        self.primary.SetLabel(state.label)
        self.primary.Enable(state.enabled)
        self.primary.SetToolTip(state.tooltip)
        self.primary.SetForegroundColour(wx.Colour(150, 50, 0) if state.warning else wx.NullColour)
        self.gauge.Show(self.uploading)
        self.cancel_btn.Show(self.uploading)
        self.refresh_btn.Enable(not self.uploading)
        self.csv_btn.Enable(bool(self.all_rows))
        if self.uploading:
            self.gauge.SetValue(int(self.progress.fraction * 100))
            self.status_text.SetLabel(self.progress.text or "Uploading…")
        elif self.last_report is not None and not self.loading:
            self.status_text.SetLabel(f"Last upload: {self.last_report.summary()}")
        else:
            self.status_text.SetLabel("")
        self.bom_page.Layout()

    # -- interaction ------------------------------------------------------------------------------------

    def _on_banner_action(self, action: str) -> None:
        """Banner buttons."""
        if action == "settings":
            self.notebook.SetSelection(1)
        elif action == "retry":
            self.reload()

    def _on_char_hook(self, event: wx.KeyEvent) -> None:
        """Arrow / Enter / Esc go to the assembly search while it has the focus."""
        if self.search_box.IsShownOnScreen() and self.search_box.handle_key(event):
            return
        if event.GetKeyCode() == wx.WXK_ESCAPE and self.changing_target and self.search_box.has_focus():
            self.end_change_target()
            return
        event.Skip()

    def _set_filter(self, mode: vm.FilterMode) -> None:
        """One of the All / Problems / Changes toggles."""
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

    def link_selected(self) -> None:
        """Open the link dialog for the selected unmatched row (needs the setting on)."""
        row = self._selected_row()
        if row is None or row.kind is not vm.RowKind.UNMATCHED or not self.settings.link_unmatched_by_search:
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
        if row is None or not row.linked or row.part_pk is None:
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
        if self.diff is None or self.target is None or self.result is None or self.uploading:
            return
        if self.diff.is_empty_server:
            self._start_upload()
            return
        unmatched = sum(u.quantity for u in self.result.unmatched)
        # Destructive and changing lines first: they are what the user must look at before confirming.
        lines = [f"{vm.MINUS} {e.label}" for e in self.diff.removed]
        for e in self.diff.changed:
            old = f"{e.server.quantity:g}" if e.server else "?"
            lines.append(f"~ {e.label}  {old} → {e.quantity:g}")
        lines += [f"+ {e.label}  ×{e.quantity:g}" for e in self.diff.added]
        dlg = ConfirmOverwriteDialog(
            self, vm.short_name(self.target), vm.change_summary(self.diff, unmatched), lines
        )
        try:
            go = dlg.ShowModal() == wx.ID_OK
        finally:
            dlg.Destroy()
        if go:
            self._start_upload()

    def _start_upload(self) -> None:
        """Write the diff on a worker; progress and Cancel keep the window alive."""
        client = self._ensure_client()
        target, diff, result = self.target, self.diff, self.result
        if client is None or target is None or diff is None:
            return
        self.uploading = True
        self._cancel.clear()
        total = max(len(diff.added) + len(diff.changed) + len(diff.removed), 1)
        self.progress = vm.UploadProgress(0, total, "Starting…")
        self.error = None
        self._update_view()
        validate = self.settings.validate_after_upload
        label = vm.short_name(target)

        def progress(done: int, total: int, text: str) -> None:
            """Worker thread: forward progress to the GUI thread."""
            self._runner.post(self._on_progress, done, total, text)

        def work() -> UploadReport:
            """Worker: sync.apply with progress and cancel hooks."""
            return apply(
                client,
                target.pk,
                diff,
                validate=validate,
                progress=progress,
                cancel=self._cancel.is_set,
                bom_result=result,
                target_label=label,
            )

        self._job(work, self._upload_done, self._upload_failed)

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
        """The upload raised something that is not a per-line error."""
        self.uploading = False
        self._show_error(exc)

    def _upload_done(self, report: UploadReport) -> None:
        """Upload finished: show the report, then reload the server's BOM to show the new state."""
        self.uploading = False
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

    # -- settings ---------------------------------------------------------------------------------------

    def _settings_saved(self, old: st.Settings, new: st.Settings, typed: str | None) -> None:
        """The Settings page saved: adopt the values and refresh what depends on them."""
        was_configured = self._configured()
        for key, pk in self.settings.last_targets.items():
            new.last_targets.setdefault(key, pk)
        self.settings = new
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

    # -- closing ----------------------------------------------------------------------------------------

    def _on_close(self, event: wx.CloseEvent) -> None:
        """Save the geometry, stop callbacks and close (also while an upload runs: it is cancelled)."""
        if self.uploading:
            self._cancel.set()
        self._closed = True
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

    def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
        """Make sure nothing is delivered to a destroyed frame (the event bubbles up from children)."""
        if event.GetEventObject() is self:
            self._closed = True
            self._runner.close()
        event.Skip()
