"""The Settings page: server address, API token, ID field and upload options."""

from __future__ import annotations

import dataclasses
import logging
import sys
import threading
from collections.abc import Callable

import wx

from .. import settings as st
from ..inventree_api import InvenTreeClient
from ..settings import Settings
from . import colours
from .dpi import px
from .widgets import BannerPanel, WrappedText, info_button
from .worker import Runner

log = logging.getLogger("inventree_bom.ui")


def _c(name: str) -> wx.Colour:
    """The palette colour ``name`` (green, red, orange, grey) of the current appearance (ui/colours.py)."""
    return wx.Colour(getattr(colours.palette(), name))


_STORE_NAMES = {
    "keyring": "the system credential store",
    "file": "a plain file (unencrypted)",
}


def storage_text(kind: str | None) -> str:
    """Wording for ``token_storage_kind`` (platform-specific name of the credential store)."""
    if kind == "keyring":
        if sys.platform == "win32":
            return "stored in Windows Credential Manager"
        if sys.platform == "darwin":
            return "stored in the macOS Keychain"
        return "stored in the system keyring"
    if kind == "file":
        return "stored in a plain file (not encrypted)"
    return "not set"


# Option saves run on pool threads: one at a time, so the file always ends with the newest choice.
_OPTION_SAVE_LOCK = threading.Lock()
# Every background write of settings.json takes this lock (the options here, the window's ignored parts), so
# two writes never interleave and the newest state wins.
SETTINGS_SAVE_LOCK = _OPTION_SAVE_LOCK


class SettingsPanel(wx.Panel):
    """Editable settings; Save writes them (and the token) in the background and tells the frame.

    The four upload options (link, DNP, compress, validate) apply and are stored the moment they are toggled;
    the server address, token, ID field and connection settings wait for **Save settings** (they need a
    connection test). Fields with edits that are not saved yet are named next to the Save button and reported
    through ``on_dirty``.
    """

    def __init__(
        self,
        parent: wx.Window,
        runner: Runner,
        get_settings: Callable[[], Settings],
        on_saved: Callable[[Settings, Settings, str | None], None],
        on_dirty: Callable[[list[str]], None] | None = None,
    ) -> None:
        """Build the controls; ``on_saved(old, new, typed_token)`` is called after a save.

        ``on_dirty(names)`` is called when the list of fields with unsaved edits changes.
        """
        super().__init__(parent)
        self._on_dirty = on_dirty
        self._dirty: list[str] = []
        self._runner = runner
        self._get_settings = get_settings
        self._on_saved = on_saved
        self._busy = False
        self._token_kind: str | None = None
        s = get_settings()
        # Plain-http addresses the user has agreed to send the token to (remembered per address).
        self._insecure_ok: set[str] = set(s.insecure_confirmed)

        # The form scrolls (a small window or a large display scaling must not hide the lower fields); the
        # Save bar sits below it, outside the scrolled area, so its buttons are always reachable.
        self._sc = wx.ScrolledWindow(self, style=wx.VSCROLL)
        self._sc.SetScrollRate(0, self.FromDIP(16))
        self.bar = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.AddSpacer(px(10))
        self.first_run = BannerPanel(self._sc, lambda _a: None)
        outer.Add(self.first_run, 0, wx.EXPAND | wx.ALL, px(12))

        body = wx.BoxSizer(wx.VERTICAL)
        body.Add(self._heading("InvenTree server"), 0, wx.BOTTOM, px(6))
        grid = wx.FlexGridSizer(0, 2, 8, 12)
        grid.AddGrowableCol(1, 1)

        self.url = wx.TextCtrl(self._sc, value=s.server_url)
        self.url.SetHint("https://inventree.example.com")
        self.url_warn = wx.StaticText(self._sc, label="")
        self.url_warn.SetForegroundColour(_c("orange"))
        grid.Add(self._label("Server URL"), 0, wx.ALIGN_CENTER_VERTICAL)
        col = wx.BoxSizer(wx.VERTICAL)
        col.Add(
            self._with_info(
                self.url,
                "Server address. A plain http:// address to another computer sends the token unencrypted.",
                "security",
                "security-http",
            ),
            0,
            wx.EXPAND,
        )
        col.Add(self.url_warn, 0, wx.TOP, px(3))
        grid.Add(col, 1, wx.EXPAND)

        self.token = wx.TextCtrl(self._sc, style=wx.TE_PASSWORD)
        self.token_status = wx.StaticText(self._sc, label="")
        self.token_status.SetForegroundColour(_c("grey"))
        grid.Add(self._label("API token"), 0, wx.ALIGN_CENTER_VERTICAL)
        col = wx.BoxSizer(wx.VERTICAL)
        col.Add(
            self._with_info(
                self.token,
                "Where the API token is kept: the system credential store, or an unencrypted file.",
                "security",
                "security-token",
            ),
            0,
            wx.EXPAND,
        )
        col.Add(self.token_status, 0, wx.TOP, px(3))
        grid.Add(col, 1, wx.EXPAND)

        self.test_btn = wx.Button(self._sc, label="Test connection")
        self.test_result = wx.StaticText(self._sc, label="")
        grid.Add((0, 0))
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.test_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        row.Add(self.test_result, 1, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, px(12))
        grid.Add(row, 1, wx.EXPAND)
        body.Add(grid, 0, wx.EXPAND)

        body.AddSpacer(px(18))
        body.Add(self._heading("Board"), 0, wx.BOTTOM, px(6))
        grid2 = wx.FlexGridSizer(0, 2, 8, 12)
        grid2.AddGrowableCol(1, 1)
        self.id_field = wx.ComboBox(self._sc, value=s.id_field, choices=[s.id_field] if s.id_field else [])
        grid2.Add(self._label("InvenTree ID field"), 0, wx.ALIGN_CENTER_VERTICAL)
        col = wx.BoxSizer(wx.VERTICAL)
        col.Add(
            self._with_info(
                self.id_field,
                "How the field's text is read: a plain number is the part ID (pk), anything else an IPN.",
                "ids",
                "ids-autodetect",
            ),
            0,
            wx.EXPAND,
        )
        hint = wx.StaticText(
            self._sc,
            label="The footprint field that holds the InvenTree part. A plain number without leading zeros "
            "(42) is taken as the InvenTree part ID (pk); anything else (RES-10K, 0603) as the IPN.",
        )
        hint.SetForegroundColour(_c("grey"))
        col.Add(hint, 0, wx.TOP, px(3))
        grid2.Add(col, 1, wx.EXPAND)
        body.Add(grid2, 0, wx.EXPAND)

        body.AddSpacer(px(18))
        body.Add(self._heading("Upload options"), 0, wx.BOTTOM, px(6))
        self.link = self._check(
            body,
            "Link unmatched parts by search",
            s.link_unmatched_by_search,
            "Lets you pick the InvenTree part for a board part that has no or an unknown ID "
            "(for that upload only; KiCad is not changed). Off: such parts are skipped.",
            ("unmatched", "unmatched-link"),
        )
        self.dnp = self._check(
            body,
            "Include DNP parts",
            s.include_dnp,
            "Parts marked Do Not Populate are part of the BOM when this is on.",
            ("skipped", "skipped-dnp"),
        )
        self.compress = self._check(
            body,
            "Compress references (R1-R4)",
            s.compress_references,
            "Writes runs of three or more designators as a range.",
            ("grouping", "grouping-compress"),
        )
        self.validate = self._check(
            body,
            "Validate BOM after upload",
            s.validate_after_upload,
            "Marks the BOM as validated in InvenTree once everything went through.",
            ("report", "report-validate"),
        )

        body.AddSpacer(px(14))
        body.Add(self._heading("Connection"), 0, wx.BOTTOM, px(6))
        self.tls = self._check(
            body,
            "Verify TLS certificate",
            s.verify_tls,
            "Turn off only for a server with a self-signed certificate that you trust.",
            ("security", "security-tls"),
        )
        trow = wx.BoxSizer(wx.HORIZONTAL)
        trow.Add(wx.StaticText(self._sc, label="Timeout (seconds)"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.timeout = wx.SpinCtrl(self._sc, min=1, max=300, initial=int(s.timeout_s), size=(px(80), -1))
        trow.Add(self.timeout, 0, wx.LEFT, px(12))
        body.Add(trow, 0, wx.TOP, px(4))

        body.AddSpacer(px(12))
        brow = wx.BoxSizer(wx.HORIZONTAL)
        self.save_btn = wx.Button(self.bar, label="Save settings")
        self.save_btn.SetDefault()
        self.remove_btn = wx.Button(self.bar, label="Remove stored token")
        self.save_result = wx.StaticText(self.bar, label="")
        # "Unsaved changes: ..." next to Save settings (orange; empty while everything is saved).
        self.dirty_label = wx.StaticText(self.bar, label="")
        self.dirty_label.SetForegroundColour(_c("orange"))
        self.dirty_label.SetFont(self.dirty_label.GetFont().Bold())
        brow.Add(self.save_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        brow.Add(self.dirty_label, 0, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, px(12))
        brow.Add(self.remove_btn, 0, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, px(8))
        brow.Add(self.save_result, 1, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, px(14))
        outer.Add(body, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, px(24))
        self._sc.SetSizer(outer)
        bar_sizer = wx.BoxSizer(wx.VERTICAL)
        bar_sizer.Add(brow, 0, wx.EXPAND | wx.ALL, px(12))
        self.bar.SetSizer(bar_sizer)
        page = wx.BoxSizer(wx.VERTICAL)
        page.Add(self._sc, 1, wx.EXPAND)
        page.Add(wx.StaticLine(self), 0, wx.EXPAND)
        page.Add(self.bar, 0, wx.EXPAND)
        self.SetSizer(page)

        self.url.Bind(wx.EVT_KILL_FOCUS, self._on_url_blur)
        self.url.Bind(wx.EVT_TEXT, lambda _e: (self._update_url_warning(), self.update_dirty()))
        self.token.Bind(wx.EVT_TEXT, lambda _e: (self._update_token_status(), self.update_dirty()))
        self.id_field.Bind(wx.EVT_TEXT, lambda _e: self.update_dirty())
        self.id_field.Bind(wx.EVT_COMBOBOX, lambda _e: self.update_dirty())
        self.timeout.Bind(wx.EVT_SPINCTRL, lambda _e: self.update_dirty())
        self.timeout.Bind(wx.EVT_TEXT, lambda _e: self.update_dirty())
        # The upload options apply at once.
        for box in (self.link, self.dnp, self.compress, self.validate):
            box.Bind(wx.EVT_CHECKBOX, self._on_option)
        self.test_btn.Bind(wx.EVT_BUTTON, self._on_test)
        self.save_btn.Bind(wx.EVT_BUTTON, lambda _e: self._save(False))
        self.remove_btn.Bind(wx.EVT_BUTTON, self._on_remove_token)
        self.tls.Bind(wx.EVT_CHECKBOX, self._on_tls_toggle)
        self._update_url_warning()
        self.refresh_token_status()

    def _relayout(self) -> None:
        """Lay out the form and its scroll range again after a label or a hint changed."""
        self._sc.Layout()
        self._sc.FitInside()
        self.Layout()

    # -- small builders ---------------------------------------------------------------------------------

    def _heading(self, text: str) -> wx.StaticText:
        """A bold section heading."""
        label = wx.StaticText(self._sc, label=text)
        font = label.GetFont().Bold()
        font.SetPointSize(font.GetPointSize() + 1)
        label.SetFont(font)
        return label

    def _label(self, text: str) -> wx.StaticText:
        """A fixed-width form label."""
        label = wx.StaticText(self._sc, label=text, size=(px(130), -1))
        return label

    def _with_info(self, control: wx.Window, tip: str, topic: str, anchor: str) -> wx.BoxSizer:
        """``control`` across a row with an (i) button at its right that opens the help at ``anchor``."""
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(control, 1, wx.ALIGN_CENTER_VERTICAL)
        row.Add(info_button(self._sc, tip, topic, anchor), 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, px(6))
        return row

    def _check(
        self, sizer: wx.BoxSizer, text: str, value: bool, hint: str, help_at: tuple[str, str] | None = None
    ) -> wx.CheckBox:
        """A checkbox (with an (i) button to the help at ``help_at``) and a grey explanation line under it."""
        box = wx.CheckBox(self._sc, label=text)
        box.SetValue(value)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(box, 0, wx.ALIGN_CENTER_VERTICAL)
        if help_at is not None:
            row.Add(info_button(self._sc, hint, *help_at), 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, px(6))
        sizer.Add(row, 0, wx.TOP, px(6))
        h = wx.StaticText(self._sc, label=hint)
        h.SetForegroundColour(_c("grey"))
        sizer.Add(h, 0, wx.LEFT, px(22))
        return box

    # -- public -----------------------------------------------------------------------------------------

    def set_first_run(self, on: bool) -> None:
        """Show / hide the welcome hint at the top."""
        if on:
            self.first_run.show_banner(
                "info",
                "Welcome! Enter the address of your InvenTree server and an API token (in InvenTree: your "
                "user menu > Account settings > Access tokens), press Test connection, then Save settings.",
            )
        else:
            self.first_run.clear()

    def set_field_names(self, names: list[str]) -> None:
        """Offer the footprint field names of the open board in the ID field dropdown."""
        current = self.id_field.GetValue()
        choices = list(names)
        if current and current not in choices:
            choices.insert(0, current)
        self.id_field.Set(choices)
        self.id_field.SetValue(current)

    def refresh_token_status(self) -> None:
        """Ask the credential store (on a worker) where the token for the typed URL is kept."""
        text = self.url.GetValue()
        self.token.SetHint("")

        def lookup() -> str | None:
            """Worker: kind of storage for the URL, or None."""
            try:
                return st.token_storage_kind(text)
            except ValueError:
                return None

        self._runner.run(lookup, self._show_token_kind, lambda _e: self._show_token_kind(None))

    def _show_token_kind(self, kind: str | None) -> None:
        """Show where the token is kept and put a placeholder into the field instead of the secret."""
        if not self:
            return
        self._token_kind = kind
        self._update_token_status()
        dots = "\u2022" * 6
        self.token.SetHint(f"{dots} (stored; type to replace)" if kind else "paste the API token here")
        self.remove_btn.Enable(kind is not None)
        self._relayout()

    def _update_token_status(self) -> None:
        """Token line: where it is stored, or a hint that typed text is not saved yet."""
        kind = self._token_kind
        if self.token.GetValue().strip():
            self.token_status.SetLabel("Token: not saved yet \u2014 press Save settings")
            self.token_status.SetForegroundColour(_c("orange"))
        else:
            self.token_status.SetLabel(f"Token: {storage_text(kind)}")
            self.token_status.SetForegroundColour(
                _c("green") if kind == "keyring" else (_c("orange") if kind == "file" else _c("grey"))
            )
        self._relayout()

    # -- url --------------------------------------------------------------------------------------------

    def _update_url_warning(self) -> None:
        """Inline warning for http:// to a non-local host, or a hint that the address is invalid."""
        text = self.url.GetValue().strip()
        msg = ""
        if text:
            try:
                if st.is_insecure_url(text):
                    msg = (
                        "⚠ This address uses plain http: the token would travel unencrypted. "
                        "Use https:// unless the server is on this computer."
                    )
            except ValueError as exc:
                msg = f"⚠ {exc}"
        self.url_warn.SetLabel(msg)
        self._relayout()

    def _on_url_blur(self, event: wx.FocusEvent) -> None:
        """Tidy the address when the field loses the focus (scheme, case, trailing slash)."""
        event.Skip()
        text = self.url.GetValue().strip()
        if text:
            try:
                self.url.ChangeValue(st.normalise_server_url(text))
            except ValueError:
                pass
        self._update_url_warning()
        self.refresh_token_status()

    def _on_tls_toggle(self, _event: wx.CommandEvent) -> None:
        """Ask before switching certificate checking off (the choice itself waits for Save settings)."""
        self.update_dirty()
        if self.tls.GetValue():
            return
        answer = wx.MessageBox(
            "Without certificate checking anybody on the network path could pose as your InvenTree "
            "server and read the API token.\n\nTurn the check off only for a server you trust (for "
            "example a self-signed "
            "certificate in your own network).\n\nTurn certificate checking off?",
            "Verify TLS certificate",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
            self,
        )
        if answer != wx.YES:
            self.tls.SetValue(True)
        self.update_dirty()

    # -- plain http -------------------------------------------------------------------------------------

    def _ask(self, message: str, title: str) -> bool:
        """Yes / No question (default No); a method of its own so tests can answer it."""
        return wx.MessageBox(message, title, wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, self) == wx.YES

    def confirm_insecure(self, url: str) -> bool:
        """True when ``url`` is safe to send the token to or the user accepted the plain-http risk for it.

        An ``http://`` address that is not on this computer sends the token unencrypted on every request. The
        user is asked once per address; the answer is stored with the settings.
        """
        try:
            insecure = st.is_insecure_url(url)
            key = st.normalise_server_url(url)
        except ValueError:
            return True  # reported elsewhere as an invalid address
        if not insecure or key in self._insecure_ok:
            return True
        if self._ask(
            f"{key} uses plain http: the API token is sent unencrypted on every request and anybody on the "
            "network path can read it.\n\nUse https:// if the server offers it. Send the token unencrypted "
            "to this address anyway?",
            "Token sent unencrypted",
        ):
            self._insecure_ok.add(key)
            return True
        return False

    def set_locked(self, locked: bool) -> None:
        """Disable the whole page while an upload runs (a settings change would swap the client under it)."""
        self.Enable(not locked)

    # -- test connection --------------------------------------------------------------------------------

    def _on_test(self, _event: wx.CommandEvent) -> None:
        """Try the typed address and token without saving anything."""
        url, typed = self.url.GetValue(), self.token.GetValue().strip()
        verify, timeout = self.tls.GetValue(), float(self.timeout.GetValue())
        try:
            url = st.normalise_server_url(url)
        except ValueError as exc:
            self._test_message(str(exc), _c("red"))
            return
        if not self.confirm_insecure(url):
            self._test_message("Not tested: the token would be sent unencrypted.", _c("orange"))
            return
        self.test_btn.Disable()
        self._test_message("Connecting…", _c("grey"))

        def probe() -> str:
            """Worker: ask the server who we are."""
            token = typed or st.get_token(url) or ""
            if not token:
                raise ValueError("No API token: type one above (or save one first).")
            client = InvenTreeClient(url, token, verify_tls=verify, timeout=timeout)
            info = client.server_info()
            user = client.whoami()
            who = f" as {user}" if user else ""
            return f"Connected to InvenTree {info['version']} (API {info['api_version']}){who}"

        self._runner.run(probe, self._test_ok, self._test_failed)

    def _test_ok(self, text: str) -> None:
        """Show the success line in green."""
        if self:
            self.test_btn.Enable()
            self._test_message("✓ " + text, _c("green"))

    def _test_failed(self, exc: BaseException) -> None:
        """Show the error in red."""
        if self:
            self.test_btn.Enable()
            self._test_message("✗ " + str(exc), _c("red"))

    def _test_message(self, text: str, colour: wx.Colour) -> None:
        """Set the result line next to the Test button."""
        self.test_result.SetForegroundColour(colour)
        self.test_result.SetLabel(text)
        self._relayout()

    # -- unsaved edits and options ----------------------------------------------------------------------

    def dirty_fields(self) -> list[str]:
        """Names of the fields with unsaved edits (the upload options apply at once: never listed)."""
        saved = self._get_settings()
        url = self.url.GetValue().strip()
        try:
            url = st.normalise_server_url(url) if url else ""
        except ValueError:
            pass  # an invalid address is a change too
        names = []
        if url != saved.server_url:
            names.append("server URL")
        if self.token.GetValue().strip():
            names.append("API token")
        if (self.id_field.GetValue().strip() or saved.id_field) != saved.id_field:
            names.append("ID field")
        if self.tls.GetValue() != saved.verify_tls:
            names.append("TLS check")
        if float(self.timeout.GetValue()) != float(saved.timeout_s):
            names.append("timeout")
        return names

    def update_dirty(self) -> None:
        """Refresh the "Unsaved changes" hint next to Save settings and tell the frame when it changed."""
        names = self.dirty_fields()
        self.dirty_label.SetLabel(f"● Unsaved changes: {', '.join(names)}" if names else "")
        self.bar.Layout()
        if names != self._dirty:
            self._dirty = names
            if self._on_dirty is not None:
                self._on_dirty(names)

    def _on_option(self, _event: wx.CommandEvent) -> None:
        """An upload option was toggled: adopt it at once (the view is rebuilt), store it in the background.

        Only the four options change; the server address, token and the rest of the page keep waiting for
        Save settings, so an edit in progress is never saved by accident.
        """
        old = self._get_settings()
        new = dataclasses.replace(
            old,
            link_unmatched_by_search=self.link.GetValue(),
            include_dnp=self.dnp.GetValue(),
            compress_references=self.compress.GetValue(),
            validate_after_upload=self.validate.GetValue(),
        )
        if new == old:
            return
        self._on_saved(old, new, None)  # the frame adopts it and rebuilds the table from memory

        def work() -> None:
            """Worker: write the frame's current settings (newest toggle wins) to settings.json."""
            with _OPTION_SAVE_LOCK:
                st.save(self._get_settings())

        self._save_message("✓ Option applied and saved", _c("green"))
        self._runner.run(
            work, None, lambda exc: self._save_message(f"Could not save the option: {exc}", _c("red"))
        )

    # -- save -------------------------------------------------------------------------------------------

    def current_values(self) -> Settings:
        """The settings as the controls show them (window geometry and last targets kept)."""
        old = self._get_settings()
        url = self.url.GetValue().strip()
        try:
            url = st.normalise_server_url(url) if url else ""
        except ValueError:
            pass  # _save reports it
        return dataclasses.replace(
            old,
            server_url=url,
            id_field=self.id_field.GetValue().strip() or old.id_field or "InvenTree",
            link_unmatched_by_search=self.link.GetValue(),
            include_dnp=self.dnp.GetValue(),
            compress_references=self.compress.GetValue(),
            validate_after_upload=self.validate.GetValue(),
            verify_tls=self.tls.GetValue(),
            timeout_s=float(self.timeout.GetValue()),
            insecure_confirmed=sorted(self._insecure_ok),
        )

    def _save(self, allow_plaintext: bool) -> None:
        """Validate, then store the token and write settings.json on a worker."""
        if self._busy:
            return
        old = self._get_settings()
        new = self.current_values()
        if new.server_url:
            try:
                st.normalise_server_url(new.server_url)
            except ValueError as exc:
                self._save_message(str(exc), _c("red"))
                return
            if not self.confirm_insecure(new.server_url):
                self._save_message("Not saved: the address uses plain http and you declined.", _c("orange"))
                return
            new = self.current_values()  # now includes the confirmation just given
        typed = self.token.GetValue().strip()
        self._busy = True
        self.save_btn.Disable()
        self._save_message("Saving…", _c("grey"))

        def work() -> str:
            """Worker: token to the credential store, settings to disk."""
            if typed and new.server_url:
                st.set_token(new.server_url, typed, allow_plaintext_fallback=allow_plaintext)
            st.save(new)
            return "ok"

        self._runner.run(
            work,
            lambda _r: self._saved(old, new, typed or None),
            lambda exc: self._save_failed(exc),
        )

    def _saved(self, old: Settings, new: Settings, typed: str | None) -> None:
        """Saved: clear the typed token, refresh the status and tell the frame."""
        if not self:
            return
        self._busy = False
        self.save_btn.Enable()
        self.token.ChangeValue("")
        self.url.ChangeValue(new.server_url)
        self.update_dirty()
        self._save_message("✓ Saved", _c("green"))
        self.refresh_token_status()
        self._on_saved(old, new, typed)

    def _save_failed(self, exc: BaseException) -> None:
        """Failed: offer the plain-file token store when the keyring is unavailable, else show the error."""
        if not self:
            return
        self._busy = False
        self.save_btn.Enable()
        if isinstance(exc, st.TokenStoreUnavailable):
            answer = wx.MessageBox(
                f"{exc}\n\nThe token can be stored in a plain, UNENCRYPTED file in your user folder "
                f"({st.settings_dir()}). Anyone who can read your files could then use the token.\n\n"
                "Store the token in a plain file?",
                "No secure token storage",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
                self,
            )
            if answer == wx.YES:
                self._save(True)
                return
            self._save_message("Not saved: the token needs a place to be stored.", _c("red"))
            return
        self._save_message(f"Could not save: {exc}", _c("red"))

    def _save_message(self, text: str, colour: wx.Colour) -> None:
        """Set the line next to the Save button."""
        self.save_result.SetForegroundColour(colour)
        self.save_result.SetLabel(text)
        self._relayout()

    def _on_remove_token(self, _event: wx.CommandEvent) -> None:
        """Delete the stored token of the typed URL (after asking)."""
        try:
            url = st.normalise_server_url(self.url.GetValue())
        except ValueError:
            return
        if (
            wx.MessageBox(
                f"Remove the stored API token for {url}?", "Remove token", wx.YES_NO | wx.ICON_QUESTION, self
            )
            != wx.YES
        ):
            return

        def work() -> None:
            """Worker: delete from the keyring and the fallback file."""
            st.delete_token(url)

        def done(_r: object) -> None:
            """Refresh the status and tell the frame the token is gone."""
            if self:
                self._save_message("Token removed.", _c("grey"))
                self.update_dirty()
                self.refresh_token_status()
                self._on_saved(self._get_settings(), self._get_settings(), "")

        self._runner.run(work, done, self._save_failed)


__all__ = ["SettingsPanel", "WrappedText", "storage_text"]
