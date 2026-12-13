"""The window against the dev InvenTree: upload to a scratch assembly, then overwrite it (notes survive)."""

from __future__ import annotations

import uuid
from pathlib import Path

import keyring
import pytest

import test_ui_smoke as smoke
from inventree_bom import settings as st
from inventree_bom.inventree_api import InvenTreeClient
from inventree_bom.ui.main_frame import MainFrame, StartOptions, load_parts_json
from test_ui_smoke import app, cfg  # noqa: F401  (fixtures: a wx.App, a private config folder and keyring)

wx = pytest.importorskip("wx")
pytestmark = pytest.mark.server
FIXTURE = Path(__file__).parent / "fixtures" / "demo_parts.json"


@pytest.fixture
def scratch(inventree_server):
    """A throw-away assembly (removed with its BOM afterwards)."""
    url, token = inventree_server
    client = InvenTreeClient(url, token)
    category = client._request("GET", "/api/part/22/")["category"]
    pk = client._request(
        "POST",
        "/api/part/",
        json={
            "name": "scratch assembly",
            "IPN": f"TEST-UI-{uuid.uuid4().hex[:8]}",
            "description": "test",
            "category": category,
            "assembly": True,
            "component": False,
            "active": True,
        },
    )["pk"]
    yield client, pk
    for item in client.get_bom(pk):
        client.delete_bom_item(item.pk)
    client._request("PATCH", f"/api/part/{pk}/", json={"active": False})
    client._request("DELETE", f"/api/part/{pk}/")


@pytest.mark.usefixtures("app", "cfg")
def test_upload_then_overwrite(scratch, inventree_server, monkeypatch):
    from inventree_bom.ui import main_frame

    client, pk = scratch
    url, token = inventree_server
    keyring.set_keyring(smoke.MemoryKeyring())
    st.set_token(url, token)
    monkeypatch.setattr(main_frame, "ReportDialog", smoke.StubDialog)
    monkeypatch.setattr(main_frame, "ConfirmOverwriteDialog", smoke.StubDialog)
    smoke.StubDialog.answer = wx.ID_OK
    s = st.Settings(server_url=url, win_x=0, win_y=0)
    s.set_last_target("ui-test.kicad_pcb", pk)
    parts = load_parts_json(str(FIXTURE))
    frame = MainFrame(StartOptions(parts=parts, board_name="ui-test.kicad_pcb", autofocus=False), s)
    frame.Show()
    frame.start()
    assert smoke.pump(lambda: frame.idle and frame.diff is not None, timeout=60)
    assert frame.diff.is_empty_server and len(frame.diff.added) == 18

    frame.on_primary()  # first upload: no confirmation
    assert smoke.pump(
        lambda: frame.last_report is not None and frame.idle and frame.diff is not None, timeout=90
    )
    assert frame.last_report.ok and len(frame.last_report.created) == 18
    bom = client.get_bom(pk)
    assert len(bom) == 18
    r_line = next(b for b in bom if b.sub_part_detail and b.sub_part_detail.ipn == "RES-10K-0603")
    client.update_bom_item(r_line.pk, note="hand written note")

    # The board loses R6 and the four standoffs: one changed line, one removed line.
    frame.parts = [p for p in frame.parts if p.ref not in ("R6", "MH1", "MH2", "MH3", "MH4")]
    frame._rebuild()
    assert len(frame.diff.changed) == 1 and len(frame.diff.removed) == 1
    frame.on_primary()  # confirmation stub says OK
    assert smoke.pump(
        lambda: frame.idle and frame.last_report is not None and frame.diff is not None, timeout=90
    )
    assert frame.last_report.ok
    after = {b.sub_part_detail.ipn: b for b in client.get_bom(pk) if b.sub_part_detail}
    assert after["RES-10K-0603"].quantity == 5 and after["RES-10K-0603"].note == "hand written note"
    assert "MECH-STANDOFF-M3" not in after and len(after) == 17
    assert frame.diff is not None and not frame.diff.has_changes  # the window shows "matches" afterwards
    frame.Close()
    smoke.pump(seconds=0.2)
