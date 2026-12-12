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


def make_frame():
    """A frame in dev mode with the fake client."""
    from inventree_bom.ui.main_frame import MainFrame, StartOptions

    parts = [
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
