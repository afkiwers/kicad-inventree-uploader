"""GUI smoke tests: build the frame with a fake client (no network, no KiCad), load, close cleanly."""

from __future__ import annotations

import threading
import time

import keyring
import keyring.backend
import keyring.errors
import pytest

from helpers import part, srv
from inventree_bom import settings as st
from inventree_bom.models import BoardPart, PartInfo, ResolveFailure

wx = pytest.importorskip("wx")


class MemoryKeyring(keyring.backend.KeyringBackend):
    """In-memory keyring."""

    priority = 1

    def __init__(self):
        super().__init__()
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        self.store.pop((service, username), None)


class FakeClient:
    """Just enough of InvenTreeClient for the window; ``gate`` blocks resolve when set."""

    gate: threading.Event | None = None

    def __init__(self, url, token, **kw):
        self.assembly = PartInfo(22, "Demo", "PCBA-DEMO", "A", "demo", True, True, False, None, "x")
        self.res = part(1, "RES-10K", name="Resistor 10k")

    def resolve(self, keys):
        if FakeClient.gate is not None:
            FakeClient.gate.wait(10)
        return {k: (self.res if k == "RES-10K" else ResolveFailure("not found")) for k in keys}

    def search_assemblies(self, text, limit=20):
        return [self.assembly]

    def search_components(self, text, limit=20, *, active_only=True):
        return [self.res]

    def get_part(self, pk):
        return self.assembly

    def get_bom(self, pk):
        return [srv(1, 1, 1, "R1")]


@pytest.fixture(scope="module")
def app():
    """One wx.App for the module (skips when no display is available)."""
    try:
        a = wx.App()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no display: {exc}")
    yield a


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    """Temporary settings folder and an in-memory keyring holding a token."""
    monkeypatch.setenv(st.CONFIG_DIR_ENV, str(tmp_path / "cfg"))
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    st.set_token("http://127.0.0.1:1", "fake-token-value")
    FakeClient.gate = None
    yield
    keyring.set_keyring(old)


def pump(until=None, seconds=0.0, timeout=10.0):
    """Dispatch GUI events until ``until()`` or for ``seconds``."""
    loop = wx.GUIEventLoop()
    active = wx.EventLoopActivator(loop)
    end = time.monotonic() + (timeout if until else seconds)
    try:
        while time.monotonic() < end:
            while loop.Pending():
                loop.Dispatch()
            loop.ProcessIdle()
            wx.GetApp().ProcessPendingEvents()
            if until and until():
                return True
            time.sleep(0.01)
    finally:
        del active
    return bool(until and until())


def make_frame(parts=None):
    """A frame in dev mode with the fake client (``parts`` replaces the default three footprints)."""
    from inventree_bom.ui.main_frame import MainFrame, StartOptions

    parts = parts or [
        BoardPart("R1", "10k", "R_0603", {"InvenTree": "RES-10K"}),
        BoardPart("R2", "10k", "R_0603", {"InvenTree": "RES-10K"}),
        BoardPart("X1", "?", "X", {"InvenTree": "UNKNOWN"}),
    ]
    s = st.Settings(server_url="http://127.0.0.1:1", win_x=0, win_y=0)
    opts = StartOptions(parts=parts, board_name="smoke.kicad_pcb", client_factory=FakeClient, autofocus=False)
    frame = MainFrame(opts, s)
    frame.Show()
    frame.start()
    return frame


def test_frame_loads_and_closes(app):
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    assert frame.GetTitle().endswith("smoke.kicad_pcb")
    assert {r.ipn for r in frame.all_rows} >= {"RES-10K", "UNKNOWN"}
    assert frame.target is None and frame.banner.kind == "info"
    frame.set_target(frame.search_box._get_search_fn()("")[0])
    assert pump(lambda: frame.idle and frame.diff is not None)
    assert frame.diff.counts["changed"] == 1  # 1 on the server, 2 on the board
    assert frame.primary.GetLabel().startswith("Overwrite BOM")
    assert frame.settings.get_last_target("smoke.kicad_pcb") == 22
    frame.Close()
    pump(seconds=0.2)
    assert frame._runner.closed


def test_close_while_request_is_running(app):
    FakeClient.gate = threading.Event()
    frame = make_frame()
    assert pump(lambda: frame._runner.running > 0, timeout=5)  # the lookup is blocked on the gate
    frame.Close()
    pump(seconds=0.2)
    FakeClient.gate.set()  # the worker finishes after the window is gone: nothing may blow up
    assert pump(lambda: frame._runner.running == 0, timeout=5)
    pump(seconds=0.2)
    assert frame._runner.closed


def test_first_run_opens_settings(app):
    from inventree_bom.ui.main_frame import MainFrame, StartOptions

    opts = StartOptions(parts=[], board_name="x.kicad_pcb", client_factory=FakeClient, autofocus=False)
    frame = MainFrame(opts, st.Settings())
    frame.Show()
    frame.start()
    assert pump(lambda: frame.idle)
    assert frame.notebook.GetSelection() == 1
    assert frame.settings_page.first_run.IsShown()
    frame.Close()
    pump(seconds=0.1)


class StubDialog:
    """Stands in for a modal dialog: remembers its arguments and answers at once."""

    answer = None  # set per test (wx.ID_OK / wx.ID_CANCEL)
    keep_existing = False
    seen: list = []

    def __init__(self, parent, *args, **kw):
        StubDialog.seen.append(args)

    def ShowModal(self):
        return StubDialog.answer

    def Destroy(self):
        pass


class WritingClient(FakeClient):
    """FakeClient that also records writes."""

    writes: list = []

    def create_bom_item(self, part, sub_part, quantity, reference, note=""):
        WritingClient.writes.append(("create", sub_part, quantity))

    def update_bom_item(self, pk, **fields):
        WritingClient.writes.append(("update", pk, fields))

    def delete_bom_item(self, pk):
        WritingClient.writes.append(("delete", pk))


def test_overwrite_confirm_and_upload(app, monkeypatch):
    from inventree_bom.ui import main_frame

    WritingClient.writes = []
    StubDialog.seen = []
    monkeypatch.setattr(main_frame, "ReportDialog", StubDialog)
    monkeypatch.setattr(main_frame, "ConfirmOverwriteDialog", StubDialog)
    frame = make_frame()
    frame.options.client_factory = WritingClient
    frame._client_sig = None
    assert pump(lambda: frame.idle and not frame.loading)
    frame.set_target(frame.search_box._get_search_fn()("")[0])
    assert pump(lambda: frame.idle and frame.diff is not None)

    StubDialog.answer = wx.ID_CANCEL  # the user declines: nothing is written
    frame.on_primary()
    assert WritingClient.writes == [] and len(StubDialog.seen) == 1

    StubDialog.answer = wx.ID_OK
    frame.on_primary()
    assert pump(lambda: frame.idle and frame.last_report is not None)
    assert ("update", 1, {"quantity": 2, "reference": "R1, R2"}) in WritingClient.writes
    assert frame.last_report.summary().startswith("0 created, 1 updated")
    frame.Close()
    pump(seconds=0.1)


# -- review fixes: upload safety, blocking checks, search, locks ------------------------------------------


class GatedClient(WritingClient):
    """WritingClient whose writes (the one update R1 -> R1, R2) block until ``gate`` is set."""

    gate: threading.Event | None = None
    bom_calls = 0

    def get_bom(self, pk):
        GatedClient.bom_calls += 1
        return [srv(1, 1, 1, "R1")]

    def create_bom_item(self, part, sub_part, quantity, reference, note=""):
        if GatedClient.gate is not None:
            GatedClient.gate.wait(10)
        WritingClient.writes.append(("create", sub_part, quantity))

    def update_bom_item(self, pk, **fields):
        if GatedClient.gate is not None:
            GatedClient.gate.wait(10)
        WritingClient.writes.append(("update", pk, fields))


def loaded_frame(monkeypatch, client_cls, parts=None):
    """A frame with a target chosen and its diff computed; dialogs stubbed to answer OK."""
    from inventree_bom.ui import main_frame

    WritingClient.writes = []
    StubDialog.seen = []
    StubDialog.answer = wx.ID_OK
    StubDialog.keep_existing = False
    monkeypatch.setattr(main_frame, "ReportDialog", StubDialog)
    monkeypatch.setattr(main_frame, "ConfirmOverwriteDialog", StubDialog)
    frame = make_frame(parts)
    frame.options.client_factory = client_cls
    frame._client_sig = None
    assert pump(lambda: frame.idle and not frame.loading)
    frame.set_target(frame.search_box._get_search_fn()("")[0])
    assert pump(lambda: frame.idle and frame.diff is not None)
    return frame


def test_closing_during_an_upload_asks_cancels_waits_and_then_closes(app, monkeypatch):
    GatedClient.gate = threading.Event()
    frame = loaded_frame(monkeypatch, GatedClient)
    frame.on_primary()
    assert frame.uploading and pump(lambda: frame._runner.critical_running == 1, timeout=5)
    asked = []
    monkeypatch.setattr(frame, "_confirm_close_during_upload", lambda: asked.append(1) or False)
    frame.Close()  # the user says No: the window stays, the upload goes on
    pump(seconds=0.2)
    assert asked == [1] and not frame._closed and frame.uploading and not frame._cancel.is_set()

    monkeypatch.setattr(frame, "_confirm_close_during_upload", lambda: asked.append(2) or True)
    frame.Close()  # Yes: cancel after the current step, but do not close while the worker runs
    pump(seconds=0.2)
    assert asked == [1, 2] and frame._cancel.is_set() and frame._close_when_done
    assert not frame._closed and frame.uploading and "Cancelling" in frame.status_text.GetLabel()
    frame.Close()  # a second click while cancelling asks nothing and closes nothing
    pump(seconds=0.1)
    assert asked == [1, 2] and not frame._closed

    GatedClient.gate.set()  # the step ends: now the window closes, and no report is shown
    assert pump(lambda: frame._closed, timeout=10)
    assert len(StubDialog.seen) == 1  # only the confirmation: no report dialog after the cancelled upload
    assert frame.last_report is None  # nothing else was shown or kept
    GatedClient.gate = None


def test_upload_disables_everything_that_could_change_the_target(app, monkeypatch):
    GatedClient.gate = threading.Event()
    frame = loaded_frame(monkeypatch, GatedClient)
    frame.on_primary()
    assert pump(lambda: frame._runner.critical_running == 1, timeout=5)
    assert not frame.refresh_btn.IsEnabled() and not frame.change_badge.IsEnabled()
    assert not frame.search_box.IsEnabled() and not frame.settings_page.IsEnabled()
    target = frame.target
    frame.begin_change_target()
    frame.set_target(part(99, "OTHER", assembly=True))
    frame.reload()
    assert not frame.changing_target and frame.target is target  # all ignored while uploading
    GatedClient.gate.set()
    assert pump(lambda: not frame.uploading and frame.last_report is not None, timeout=10)
    assert frame.settings_page.IsEnabled() and frame.refresh_btn.IsEnabled()
    GatedClient.gate = None
    frame.Close()
    pump(seconds=0.1)


class MovingClient(GatedClient):
    """get_bom answers differently from the second call on (somebody edited the BOM meanwhile)."""

    def get_bom(self, pk):
        GatedClient.bom_calls += 1
        if GatedClient.bom_calls == 1:
            return [srv(1, 1, 1, "R1")]
        return [srv(1, 1, 2, "R1, R2")]


def test_upload_is_aborted_when_the_server_bom_changed_since_it_was_loaded(app, monkeypatch):
    GatedClient.gate = None
    GatedClient.bom_calls = 0
    frame = loaded_frame(monkeypatch, MovingClient)
    assert frame.diff.counts["changed"] == 1
    frame.on_primary()
    assert pump(lambda: not frame.uploading and frame.notice, timeout=10)
    assert WritingClient.writes == []  # nothing written
    assert frame.last_report is None
    assert "changed since it was loaded" in frame.banner.text
    assert frame.diff.counts == {**frame.diff.counts, "changed": 0, "unchanged": 1}  # the refreshed view
    frame.Close()
    pump(seconds=0.1)


class LockedClient(GatedClient):
    """The assembly is locked in InvenTree."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.assembly = PartInfo(
            22, "Demo", "PCBA-DEMO", "A", "demo", True, True, False, None, "x", locked=True
        )


def test_locked_target_blocks_the_upload_with_a_clear_banner(app, monkeypatch):
    frame = loaded_frame(monkeypatch, LockedClient)
    assert frame.banner.kind == "error" and "locked" in frame.banner.text
    assert not frame.primary.IsEnabled() and "locked" in frame.primary.GetToolTipText()
    frame.on_primary()  # even a direct call does nothing
    assert StubDialog.seen == [] and WritingClient.writes == []
    frame.Close()
    pump(seconds=0.1)


def test_duplicate_designator_blocks_the_upload_in_the_window(app, monkeypatch):
    parts = [
        BoardPart("R1", "10k", "R_0603", {"InvenTree": "RES-10K"}),
        BoardPart("R1", "10k", "R_0603", {"InvenTree": "RES-10K"}),
    ]
    frame = loaded_frame(monkeypatch, WritingClient, parts)
    assert frame.banner.kind == "error" and "R1 is used by 2 footprints" in frame.banner.text
    assert not frame.primary.IsEnabled()
    frame.Close()
    pump(seconds=0.1)


def test_keep_existing_choice_skips_the_removals(app, monkeypatch):
    parts = [
        BoardPart("R1", "10k", "R_0603", {"InvenTree": "RES-10K"}),
        BoardPart("X1", "?", "X", {"InvenTree": "UNKNOWN"}),  # unmatched: the server line may be its
    ]

    class TwoLines(WritingClient):
        def get_bom(self, pk):
            return [srv(1, 1, 1, "R1"), srv(2, 9, 1, "X1")]

    frame = loaded_frame(monkeypatch, TwoLines, parts)
    assert frame.diff.at_risk == 1
    StubDialog.keep_existing = True
    frame.on_primary()
    assert pump(lambda: not frame.uploading and frame.last_report is not None, timeout=10)
    assert [w for w in WritingClient.writes if w[0] == "delete"] == []
    assert len(frame.last_report.kept) == 1  # the server line of the unmatched part stays
    StubDialog.keep_existing = False
    frame.Close()
    pump(seconds=0.1)


def test_second_window_for_the_same_board_closes_with_a_message(app, monkeypatch):
    from inventree_bom.ui.main_frame import MainFrame, StartOptions

    first = make_frame()
    assert pump(lambda: first.idle and not first.loading)
    told = []
    parts = [BoardPart("R1", "10k", "R_0603", {"InvenTree": "RES-10K"})]
    opts = StartOptions(parts=parts, board_name="smoke.kicad_pcb", client_factory=FakeClient, autofocus=False)
    second = MainFrame(opts, st.Settings(server_url="http://127.0.0.1:1", win_x=0, win_y=0))
    monkeypatch.setattr(second, "_notify", lambda text: told.append(text))
    second.Show()
    second.start()
    assert pump(lambda: second._closed, timeout=10)
    assert told and "already open" in told[0]
    assert not first._closed  # the first window is not affected
    first.Close()
    pump(seconds=0.1)
    third = MainFrame(opts, st.Settings(server_url="http://127.0.0.1:1", win_x=0, win_y=0))  # lock released
    third.Show()
    third.start()
    assert pump(lambda: third.idle and not third.loading)
    assert not third._closed
    third.Close()
    pump(seconds=0.1)


def test_search_results_are_stale_from_the_first_keystroke(app):
    from inventree_bom.ui.widgets import PartSearchBox
    from inventree_bom.ui.worker import Runner

    gate = threading.Event()
    answers = {"a": [part(1, "AAA", assembly=True)], "ab": [part(2, "ABB", assembly=True)]}

    def search(text):
        if text == "ab":
            gate.wait(10)
        return answers.get(text, [])

    picked = []
    frame = wx.Frame(None)
    runner = Runner()
    box = PartSearchBox(frame, runner, lambda: search, picked.append, "search")
    frame.Show()
    box.search_now("a")
    assert pump(lambda: box.selected_part() is not None)
    assert box.selected_part().ipn == "AAA" and not box.stale

    box.search.SetValue("ab")  # typing: the visible AAA row belongs to "a", not to "ab"
    assert box.stale and box.selected_part() is None
    box.pick_current()
    box._enter()  # debounce still pending: this starts the search for "ab" (does not pick AAA)
    assert picked == [] and box._inflight
    box._enter()  # in flight: Enter does nothing
    box.pick_current()
    assert picked == [] and box.stale
    gate.set()
    assert pump(lambda: not box.stale)
    assert box.selected_part().ipn == "ABB"
    box.pick_current()
    assert [p.ipn for p in picked] == ["ABB"]
    runner.close()
    frame.Destroy()
    pump(seconds=0.1)


def test_insecure_http_must_be_confirmed_once_per_address(app, monkeypatch):
    frame = make_frame()
    assert pump(lambda: frame.idle and not frame.loading)
    panel = frame.settings_page
    asked = []
    monkeypatch.setattr(panel, "_ask", lambda msg, title: asked.append(msg) or False)
    assert panel.confirm_insecure("https://inv.example.com") is True
    assert panel.confirm_insecure("http://127.0.0.1:8090") is True  # this computer: no question
    assert asked == []
    assert panel.confirm_insecure("http://inv.example.com") is False and len(asked) == 1
    monkeypatch.setattr(panel, "_ask", lambda msg, title: asked.append(msg) or True)
    assert panel.confirm_insecure("http://inv.example.com") is True and len(asked) == 2
    assert panel.confirm_insecure("http://inv.example.com") is True and len(asked) == 2  # remembered
    assert panel.current_values().insecure_confirmed == ["http://inv.example.com"]
    frame.Close()
    pump(seconds=0.1)
