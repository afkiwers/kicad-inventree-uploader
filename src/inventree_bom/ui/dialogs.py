"""Modal dialogs: link an unmatched part, confirm an overwrite, show the upload report."""

from __future__ import annotations

from collections.abc import Callable

import wx

from ..models import PartInfo
from ..sync import StepStatus, UploadReport
from . import colours
from . import viewmodel as vm
from .dpi import clamp_to_display, px
from .icons import set_window_icon
from .widgets import PartSearchBox, WrappedText, info_button, stretch_last_column
from .worker import Runner


class LinkDialog(wx.Dialog):
    """Pick the InvenTree component for an unmatched board line with a search-as-you-type list."""

    def __init__(
        self,
        parent: wx.Window,
        runner: Runner,
        get_search_fn: Callable[[], Callable[[str], list[PartInfo]] | None],
        heading: str,
        detail: str,
    ) -> None:
        """Build the dialog; ``heading`` names the board line, ``detail`` shows its value and footprint."""
        super().__init__(
            parent,
            title="Link part",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        set_window_icon(self)
        self.chosen: PartInfo | None = None
        sizer = wx.BoxSizer(wx.VERTICAL)
        title = wx.StaticText(self, label=heading)
        title.SetFont(title.GetFont().Bold())
        sizer.Add(title, 0, wx.ALL, px(12))
        info = WrappedText(self, detail)
        sizer.Add(info, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, px(12))
        sizer.Add(
            wx.StaticText(self, label="Search the InvenTree components (IPN, name, description):"),
            0,
            wx.LEFT | wx.RIGHT,
            px(12),
        )
        self.box = PartSearchBox(
            self,
            runner,
            get_search_fn,
            self._picked,
            "Search InvenTree components…",
            list_rows=5,
            show_empty_search=False,
            always_show_list=True,
            what="components",
        )
        sizer.Add(self.box, 0, wx.ALL | wx.EXPAND, px(12))
        note = wx.StaticText(
            self, label="The link is used for this upload only; nothing is written back to KiCad."
        )
        note.SetForegroundColour(wx.Colour(colours.palette().grey_soft))
        sizer.Add(note, 0, wx.LEFT | wx.RIGHT, px(12))
        btns = wx.StdDialogButtonSizer()
        self.ok = wx.Button(self, wx.ID_OK, "Link part")
        self.ok.Disable()
        btns.AddButton(self.ok)
        btns.AddButton(wx.Button(self, wx.ID_CANCEL))
        btns.Realize()
        sizer.Add(btns, 0, wx.ALL | wx.ALIGN_RIGHT, px(12))
        # Size to the content (the result list has a fixed number of rows), a bit wider than its minimum.
        self.SetSizerAndFit(sizer)
        self.SetSize(clamp_to_display(wx.Size(max(self.GetSize().width, px(800)), self.GetSize().height)))
        self.box.list.Bind(
            wx.EVT_LIST_ITEM_SELECTED, lambda _e: self.ok.Enable(self.box.selected_part() is not None)
        )
        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        wx.CallAfter(self.box.focus)

    def _picked(self, part: PartInfo) -> None:
        """A result was clicked / confirmed with Enter: close with it."""
        self.chosen = part
        self.EndModal(wx.ID_OK)

    def _on_ok(self, _event: wx.CommandEvent) -> None:
        """The Link button: take the highlighted result."""
        part = self.box.selected_part()
        if part is not None:
            self._picked(part)

    def _on_key(self, event: wx.KeyEvent) -> None:
        """Let the search box have Up / Down / Enter / Esc first; Esc with a closed list cancels."""
        if not self.box.handle_key(event):
            event.Skip()


class ConfirmOverwriteDialog(wx.Dialog):
    """Summarise what Overwrite will do and ask for confirmation.

    ``plans`` holds the wording and list for both choices of the checkbox "Don't remove or reduce existing
    lines": key ``False`` is the board-is-the-truth overwrite, key ``True`` the add-and-update-only variant.
    ``warning`` (with ``warning_lines``) is shown in a highlighted box above the summary.
    """

    def __init__(
        self,
        parent: wx.Window,
        target: str,
        plans: dict[bool, vm.ConfirmPlan],
        warning: str = "",
        warning_lines: list[str] | None = None,
        show_keep: bool = False,
        keep_default: bool = False,
    ) -> None:
        """Build the dialog; the checkbox exists only when ``show_keep`` (lines would be removed)."""
        super().__init__(parent, title="Overwrite BOM?", style=wx.DEFAULT_DIALOG_STYLE)
        set_window_icon(self)
        self._plans = plans
        width = px(540)
        sizer = wx.BoxSizer(wx.VERTICAL)
        head = wx.StaticText(self, label=f"Overwrite the BOM of {target}?")
        font = head.GetFont().Bold()
        font.SetPointSize(font.GetPointSize() + 1)
        head.SetFont(font)
        sizer.Add(head, 0, wx.ALL, px(14))
        if warning:
            box = wx.Panel(self)
            pal = colours.palette()
            box.SetBackgroundColour(wx.Colour(pal.notice_bg))
            inner = wx.BoxSizer(wx.VERTICAL)
            text = wx.StaticText(box, label="\u26a0 " + warning)
            text.SetForegroundColour(wx.Colour(pal.notice_fg))
            text.SetFont(text.GetFont().Bold())
            text.Wrap(width - px(24))
            inner.Add(text, 0, wx.ALL, px(8))
            shown = list(warning_lines or [])
            more = len(shown) - 6
            lines = [f"\u2022 {x}" for x in shown[:6]] + ([f"\u2022 ... and {more} more"] if more > 0 else [])
            if lines:
                items = wx.StaticText(box, label="\n".join(lines))
                items.SetForegroundColour(wx.Colour(pal.notice_fg))
                items.Wrap(width - px(24))
                inner.Add(items, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, px(8))
            box.SetSizer(inner)
            sizer.Add(box, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, px(14))
        self.body = wx.StaticText(self, label="")
        sizer.Add(self.body, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, px(14))
        self.box = wx.ListBox(self, size=(width, px(130)))
        sizer.Add(self.box, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, px(14))
        self.keep: wx.CheckBox | None = None
        if show_keep:
            self.keep = wx.CheckBox(self, label="Don't remove or reduce existing lines (add and update only)")
            self.keep.SetValue(keep_default)
            self.keep.Bind(wx.EVT_CHECKBOX, lambda _e: self._show_plan())
            keep_row = wx.BoxSizer(wx.HORIZONTAL)
            keep_row.Add(self.keep, 0, wx.ALIGN_CENTER_VERTICAL)
            keep_row.Add(
                info_button(
                    self,
                    "What this option does and why it is ticked when board parts are unmatched.",
                    "existing",
                    "existing-keep",
                ),
                0,
                wx.ALIGN_CENTER_VERTICAL | wx.LEFT,
                px(6),
            )
            sizer.Add(keep_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, px(14))
        btns = wx.BoxSizer(wx.HORIZONTAL)
        btns.AddStretchSpacer()
        cancel = wx.Button(self, wx.ID_CANCEL, "Cancel")
        ok = wx.Button(self, wx.ID_OK, "Overwrite")
        ok.SetForegroundColour(wx.Colour(colours.palette().danger_button))
        btns.Add(cancel, 0, wx.RIGHT, px(8))
        btns.Add(ok, 0)
        sizer.Add(btns, 0, wx.ALL | wx.EXPAND, px(14))
        cancel.SetDefault()
        self._width = width
        self._show_plan()
        self.SetSizerAndFit(sizer)
        self.CentreOnParent()

    @property
    def keep_existing(self) -> bool:
        """True when the user chose to add and update only."""
        return bool(self.keep is not None and self.keep.GetValue())

    def _show_plan(self) -> None:
        """Fill the sentence and the list for the current state of the checkbox."""
        plan = self._plans[self.keep_existing]
        self.body.SetLabel(f"{plan.summary} Unchanged lines and their notes stay.")
        self.body.Wrap(self._width)
        self.box.Set(plan.lines)
        if self.GetSizer() is not None:
            self.Layout()
            self.Fit()


class ReportDialog(wx.Dialog):
    """The upload report: summary on top, every step in a read-only list, copy / save / open buttons."""

    def __init__(
        self,
        parent: wx.Window,
        report: UploadReport,
        open_in_inventree: Callable[[], None] | None = None,
    ) -> None:
        """Build the dialog from an :class:`UploadReport`."""
        super().__init__(
            parent,
            title="Upload report",
            size=clamp_to_display(wx.Size(px(1000), px(680))),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        set_window_icon(self)
        self.report = report
        self._open = open_in_inventree
        sizer = wx.BoxSizer(wx.VERTICAL)
        ok = report.ok
        headline = (
            "Upload finished"
            if ok
            else ("Upload cancelled" if report.cancelled else "Upload finished with errors")
        )
        if report.target:
            headline += f": {report.target}"
        head = wx.StaticText(self, label=headline)
        font = head.GetFont().Bold()
        font.SetPointSize(font.GetPointSize() + 2)
        head.SetFont(font)
        pal = colours.palette()
        head.SetForegroundColour(wx.Colour(pal.report_ok if ok else pal.report_failed))
        sizer.Add(head, 0, wx.ALL, px(12))
        summary = report.summary()
        if report.included:
            summary += f", {len(report.included)} included manually"
        if report.ignored:
            summary += f", {len(report.ignored)} ignored"
        if report.skipped:
            summary += f", {len(report.skipped)} not uploaded"
        if report.kept:
            summary += f", {len(report.kept)} existing kept"
        sizer.Add(wx.StaticText(self, label=summary), 0, wx.LEFT | wx.RIGHT, px(12))
        if report.validated is not None:
            text = (
                "BOM validated." if report.validated else f"BOM validation failed: {report.validate_message}"
            )
            if report.validated and report.validate_message:
                text = f"BOM validated ({report.validate_message})."
            sizer.Add(wx.StaticText(self, label=text), 0, wx.LEFT | wx.RIGHT | wx.TOP, px(12))

        self.list = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.BORDER_SIMPLE)
        for i, (title, w) in enumerate(
            (
                ("Result", px(130)),
                ("Action", px(70)),
                ("Part / board part", px(280)),
                ("Qty", px(50)),
                ("References", px(160)),
                ("Message", px(300)),
            )
        ):
            self.list.InsertColumn(i, title, width=w)
        for s in report.steps:
            idx = self.list.InsertItem(self.list.GetItemCount(), s.status.value)
            for col, val in enumerate(
                (s.action, s.label, f"{s.quantity:g}", s.reference, s.message), start=1
            ):
                self.list.SetItem(idx, col, val)
            if s.status is StepStatus.FAILED:
                self.list.SetItemTextColour(idx, wx.Colour(pal.report_failed))
            elif s.status is StepStatus.NOT_DONE:
                self.list.SetItemTextColour(idx, wx.Colour(pal.grey_faint))
        # Groups after the uploaded lines, each under a heading row; a skipped entry reads
        # "refs (id): reason", so the board part goes into the Part column and the reason into Message.
        if report.kept:
            self._heading_row(f"Kept on the server, not removed or reduced ({len(report.kept)})")
            for text in report.kept:
                what, _sep, why = text.partition(": ")
                idx = self.list.InsertItem(self.list.GetItemCount(), "kept")
                self.list.SetItem(idx, 2, what)
                self.list.SetItem(idx, 5, why)
                self.list.SetItemTextColour(idx, wx.Colour(pal.grey_soft))
        if report.unchanged:
            self._heading_row(f"Unchanged ({len(report.unchanged)})")
            for text in report.unchanged:
                idx = self.list.InsertItem(self.list.GetItemCount(), "unchanged")
                self.list.SetItem(idx, 2, text)
                self.list.SetItemTextColour(idx, wx.Colour(pal.grey_soft))
        if report.included:
            self._heading_row(f"Included manually ({len(report.included)})")
            for text in report.included:
                what, _sep, why = text.partition(": ")
                idx = self.list.InsertItem(self.list.GetItemCount(), "included")
                self.list.SetItem(idx, 2, what)
                self.list.SetItem(idx, 5, why)
                self.list.SetItemTextColour(idx, wx.Colour(pal.grey_soft))
        if report.ignored:
            self._heading_row(f"Ignored, no part in InvenTree ({len(report.ignored)})")
            for text in report.ignored:
                what, _sep, why = text.partition(": ")
                idx = self.list.InsertItem(self.list.GetItemCount(), "ignored")
                self.list.SetItem(idx, 2, what)
                self.list.SetItem(idx, 5, why)
                self.list.SetItemTextColour(idx, wx.Colour(pal.grey_soft))
        if report.skipped:
            self._heading_row(f"Not uploaded ({len(report.skipped)})")
            for text in report.skipped:
                what, _sep, why = text.partition(": ")
                idx = self.list.InsertItem(self.list.GetItemCount(), "not uploaded")
                self.list.SetItem(idx, 2, what)
                self.list.SetItem(idx, 5, why)
                self.list.SetItemTextColour(idx, wx.Colour(pal.report_skipped))
        self.list.Bind(wx.EVT_SIZE, lambda e: (e.Skip(), wx.CallAfter(self._fit_columns)))
        sizer.Add(self.list, 1, wx.ALL | wx.EXPAND, px(12))

        btns = wx.BoxSizer(wx.HORIZONTAL)
        md = wx.Button(self, label="Copy as Markdown")
        csv_btn = wx.Button(self, label="Save as CSV…")
        md.Bind(wx.EVT_BUTTON, self._copy_md)
        csv_btn.Bind(wx.EVT_BUTTON, self._save_csv)
        btns.Add(md, 0, wx.RIGHT, px(8))
        btns.Add(csv_btn, 0, wx.RIGHT, px(8))
        if open_in_inventree is not None:
            web = wx.Button(self, label="Open in InvenTree")
            web.Bind(wx.EVT_BUTTON, lambda _e: self._open() if self._open else None)
            btns.Add(web, 0)
        btns.AddStretchSpacer()
        close = wx.Button(self, wx.ID_CLOSE, "Close")
        close.SetDefault()
        close.Bind(wx.EVT_BUTTON, lambda _e: self.EndModal(wx.ID_CLOSE))
        btns.Add(close, 0)
        sizer.Add(btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, px(12))
        self.SetSizer(sizer)
        self.SetEscapeId(wx.ID_CLOSE)
        wx.CallAfter(self._fit_columns)

    def _heading_row(self, text: str) -> None:
        """Add a bold grey row that starts a group of the report."""
        idx = self.list.InsertItem(self.list.GetItemCount(), text)
        self.list.SetItemFont(idx, self.list.GetFont().Bold())
        self.list.SetItemBackgroundColour(idx, wx.Colour(colours.palette().group_bg))

    def _fit_columns(self) -> None:
        """Fit the Message column to the dialog width (no horizontal scrollbar)."""
        if self:
            stretch_last_column(self.list, 200)

    def _copy_md(self, _event: wx.CommandEvent) -> None:
        """Put the Markdown report on the clipboard."""
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(self.report.to_markdown()))
            finally:
                wx.TheClipboard.Close()

    def _save_csv(self, _event: wx.CommandEvent) -> None:
        """Ask for a file name and write the CSV report (UTF-8 with BOM so Excel reads umlauts)."""
        with wx.FileDialog(
            self,
            "Save the report as CSV",
            wildcard="CSV files (*.csv)|*.csv",
            defaultFile="bom-upload-report.csv",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = dlg.GetPath()
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                fh.write(self.report.to_csv())
        except OSError as exc:
            wx.MessageBox(f"Could not save the file: {exc}", "Save as CSV", wx.OK | wx.ICON_ERROR, self)
