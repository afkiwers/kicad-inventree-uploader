"""Ignored parts (jumpers without an InvenTree part) and the Upload / Overwrite button's tooltip."""

from __future__ import annotations

import json

import keyring
import pytest

from helpers import bp, part, srv
from inventree_bom import settings as st
from inventree_bom.bom_model import build_lines
from inventree_bom.diff import diff_bom
from inventree_bom.models import BoardPart, ResolveFailure
from inventree_bom.sync import UploadReport, apply, ignored_from
from inventree_bom.ui import viewmodel as vm

RES = part(1, "RES-10K", name="Resistor")
ASSY = part(99, "PCBA", assembly=True)
NOT_FOUND = ResolveFailure("not found")


# ------------------------------------------------------------------------------------------ model


def test_ignored_unmatched_parts_leave_unmatched_and_are_listed():
    parts = [bp("R1", pn="RES-10K"), bp("JP1", "jumper", "SolderJumper"), bp("JP2", "jumper", "SolderJumper")]
    res = build_lines(parts, "PN", {"RES-10K": RES}, ignore=frozenset({"JP1"}))
    assert [s.ref for s in res.ignored] == ["JP1"]
    assert res.ignored[0].reason == "ignored by you" and "no PN field" in res.ignored[0].was
    assert [u.refs for u in res.unmatched] == [["JP2"]]  # the other one of the same group stays unmatched
    res = build_lines(parts, "PN", {"RES-10K": RES}, ignore=frozenset({"JP1", "JP2"}))
    assert res.unmatched == [] and [s.ref for s in res.ignored] == ["JP1", "JP2"]


def test_ignoring_wins_over_a_group_link_but_forced_wins_over_ignoring():
    link = {"jumper | SolderJumper": RES}
    res = build_lines(
        [bp("JP1", "jumper", "SolderJumper")], "PN", {}, manual_links=link, ignore=frozenset({"JP1"})
    )
    assert [s.ref for s in res.ignored] == ["JP1"] and res.lines == []
    res = build_lines([bp("C1", dnp=True)], "PN", {}, ignore=frozenset({"C1"}))
    assert (
        [s.ref for s in res.ignored] == ["C1"] and res.skipped == [] and res.ignored[0].was == "skipped: DNP"
    )
    res = build_lines(
        [bp("C1", dnp=True)], "PN", {}, force_include=frozenset({"C1"}), ignore=frozenset({"C1"})
    )
    assert res.ignored == [] and [s.ref for s in res.forced] == ["C1"]


def test_an_ignored_part_that_now_resolves_is_uploaded_with_a_warning():
    res = build_lines([bp("JP1", pn="RES-10K")], "PN", {"RES-10K": RES}, ignore=frozenset({"JP1"}))
    assert res.ignored == [] and res.stale_ignored == ["JP1"]
    (line,) = res.lines
    assert line.refs == ["JP1"] and "marked as ignored but now has an InvenTree part" in line.warnings[0]
    row = vm.build_rows(res, None)[0]
    assert row.unignore_refs == ("JP1",) and row.has_warning


def test_ignored_rows_summary_and_filters():
    parts = [bp("R1", pn="RES-10K"), bp("JP1", "jumper", "SJ"), bp("X1", "?", "X")]
    res = build_lines(parts, "PN", {"RES-10K": RES}, ignore=frozenset({"JP1"}))
    rows = vm.build_rows(res, None)
    left_out = vm.skipped_rows(res)
    ignored = [r for r in left_out if r.kind is vm.RowKind.IGNORED]
    assert [r.first_ref for r in ignored] == ["JP1"]
    assert ignored[0].status_text == "○ Ignored" and ignored[0].note == "ignored by you"
    assert ignored[0].unignore_refs == ("JP1",) and not ignored[0].is_problem
    assert vm.filter_rows(rows + left_out, vm.FilterMode.ALL) == rows
    assert vm.filter_rows(rows + left_out, vm.FilterMode.PROBLEMS) == [r for r in rows if r.is_problem]
    assert ignored[0] in vm.filter_rows(rows + left_out, vm.FilterMode.SKIPPED)
    summary = vm.summary_text(res, 3)
    assert "1 ignored" in summary and "1 unmatched (skipped)" in summary
    assert "unmatched" not in vm.summary_text(
        build_lines(parts, "PN", {"RES-10K": RES}, ignore=frozenset({"JP1", "X1"})), 3
    )


def test_context_actions_for_ignoring():
    res = build_lines(
        [bp("JP1", "j", "SJ"), bp("JP2", "j", "SJ"), bp("TP1", "t", "TP"), bp("C1", dnp=True)],
        "PN",
        {},
        ignore=frozenset({"TP1"}),
    )
    unmatched = [r for r in vm.build_rows(res, None) if r.kind is vm.RowKind.UNMATCHED]
    (acts,) = [vm.context_actions(unmatched, False)]
    ignore = next(a for a in acts if a.action == "ignore")
    assert ignore.label == "Ignore 2 parts (no part in InvenTree)"  # the group JP1, JP2
    one = [r for r in vm.skipped_rows(res) if r.first_ref == "C1"]
    assert next(a for a in vm.context_actions(one, False) if a.action == "ignore").label == (
        "Ignore C1 (no part in InvenTree)"
    )
    ign = [r for r in vm.skipped_rows(res) if r.kind is vm.RowKind.IGNORED]
    labels = {a.action: a.label for a in vm.context_actions(ign, False, ignored_total=1, skipped_view=True)}
    assert labels["unignore"] == "Stop ignoring TP1" and labels["clear_ignored"] == "Clear ignored parts (1)"
    assert "clear_ignored" not in {a.action for a in vm.context_actions(ign, False, 1, False)}
    assert "ignore" not in {a.action for a in vm.context_actions(ign, False, 1, True)}


def test_confirmation_report_and_upload_say_ignored():
    res = build_lines(
        [bp("R1", pn="RES-10K"), bp("JP1", "j", "SJ"), bp("JP2", "j", "SJ")],
        "PN",
        {"RES-10K": RES},
        ignore=frozenset({"JP1", "JP2"}),
    )
    diff = diff_bom([], res.lines, ASSY.pk)
    plan = vm.confirm_plan(diff, 0, res.skipped, res.forced, res.ignored)
    assert plan.summary.endswith("2 ignored.") and "unmatched" not in plan.summary
    assert plan.lines[-1] == "○ ignored by you (no part in InvenTree): JP1, JP2"
    assert vm.change_summary(diff, 0) == "+1 added, ~0 changed, −0 removed."  # no ignored part: unchanged

    lines = ignored_from(res)
    assert lines[0].startswith("JP1: ignored by you (was unmatched, no PN field")
    rep = UploadReport(ignored=lines)
    assert (
        "## Ignored (no part in InvenTree)" in rep.to_markdown() and "Not uploaded" not in rep.to_markdown()
    )
    assert ",ignored," in rep.to_csv()

    class Writer:
        """A client that accepts every write."""

        def create_bom_item(self, *a, **k):
            """Pretend to create."""

    report = apply(Writer(), 99, diff, bom_result=res)
    assert report.ignored == lines and report.skipped == []


# ------------------------------------------------------------------------------------------ settings


def test_ignored_parts_round_trip_and_survive_garbage(tmp_path, monkeypatch):
    monkeypatch.setenv(st.CONFIG_DIR_ENV, str(tmp_path))
    s = st.Settings()
    s.set_ignored("a.kicad_pcb", ["JP10", "JP2", " JP2 ", "", "TP1"])
    s.set_ignored("b.kicad_pcb", ["X1"])
    st.save(s)
    loaded = st.load()
    assert loaded.get_ignored("a.kicad_pcb") == frozenset({"JP2", "JP10", "TP1"})
    assert loaded.ignored_parts[st.board_key("a.kicad_pcb")] == ["JP2", "JP10", "TP1"]  # natural order
    assert loaded.get_ignored("c.kicad_pcb") == frozenset()
    loaded.set_ignored("b.kicad_pcb", [])
    assert st.board_key("b.kicad_pcb") not in loaded.ignored_parts
    raw = json.loads(st.settings_path().read_text(encoding="utf-8"))
    raw["ignored_parts"] = {"x": "JP1", "y": ["JP3", 5, None], "z": []}
    st.settings_path().write_text(json.dumps(raw), encoding="utf-8")
    assert st.load().ignored_parts == {st.board_key("y"): ["JP3"]}
    raw["ignored_parts"] = ["not", "a", "dict"]
    st.settings_path().write_text(json.dumps(raw), encoding="utf-8")
    assert st.load().ignored_parts == {}


# ------------------------------------------------------------------------------------------ the button text


BASE = dict(busy=False, uploading=False, has_result=True, has_target=True, has_error=False)


def _same_diff():
    """A server BOM equal to the board's."""
    res = build_lines([bp("R1", pn="RES-10K")], "PN", {"RES-10K": RES})
    return res, diff_bom([srv(1, 1, 1, "R1")], res.lines, ASSY.pk)


def test_button_reason_for_every_disabled_state():
    res, same = _same_diff()
    empty = diff_bom([], res.lines, ASSY.pk)
    cases = [
        (dict(uploading=True), None, "Cancel upload"),
        (
            dict(busy=True, loading_text="Reading board from KiCad…"),
            None,
            "Please wait: Reading board from KiCad…",
        ),
        (
            dict(has_error=True, error_text="InvenTree is not reachable: boom."),
            None,
            "not reachable: boom. Use Retry",
        ),
        (dict(configured=False, has_result=False), None, "server address and API token in Settings"),
        (dict(blocked="R1 is used by 2 footprints."), None, "R1 is used by 2 footprints."),
        (dict(has_result=False), None, "board has not been read"),
        (dict(has_target=False), None, "Choose the InvenTree assembly"),
        ({}, None, "BOM has not been loaded"),
        ({}, same, "Nothing to upload: the InvenTree BOM already matches the board."),
        ({}, diff_bom([], [], ASSY.pk), "No board part is matched"),
    ]
    for kw, diff, text in cases:
        state = vm.primary_button(**{**BASE, **kw}, diff=diff)
        assert not state.enabled and text in state.tooltip, (kw, state)
    assert vm.primary_button(**BASE, diff=empty).tooltip == "Adds 1 line to the assembly."
    on = vm.primary_button(**BASE, diff=empty, target_label="PCBA-DEMO Rev A")
    assert on.enabled and on.tooltip == "Adds 1 line to PCBA-DEMO Rev A."


def test_button_text_when_overwriting_and_with_unsaved_settings():
    res = build_lines([bp("R1", pn="RES-10K"), bp("R2", pn="RES-10K")], "PN", {"RES-10K": RES})
    diff = diff_bom([srv(1, 1, 1, "R1"), srv(2, 5, 1, "Q1")], res.lines, ASSY.pk)
    state = vm.primary_button(**BASE, diff=diff, target_label="PCBA-X", unsaved=True)
    assert state.enabled and state.label.startswith("Overwrite")
    assert "Overwrites PCBA-X: +0 added, ~1 changed, −1 removed." in state.tooltip
    assert "confirm" in state.tooltip and "unsaved changes" in state.tooltip


# ------------------------------------------------------------------------------------------ the window

wx = pytest.importorskip("wx")

from test_ui_smoke import FakeClient, MemoryKeyring, pump  # noqa: E402


@pytest.fixture(scope="module")
def app():
    """One wx.App for the module (skips without a display)."""
    try:
        a = wx.App()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no display: {exc}")
    yield a


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    """Private settings folder and a keyring with a token."""
    monkeypatch.setenv(st.CONFIG_DIR_ENV, str(tmp_path / "cfg"))
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    st.set_token("http://127.0.0.1:1", "fake-token-value")
    yield
    keyring.set_keyring(old)


BOARD = [
    BoardPart("R1", "10k", "R_0603", {"InvenTree": "RES-10K"}),
    BoardPart("JP1", "jumper", "SolderJumper", {}),
    BoardPart("JP2", "jumper", "SolderJumper", {}),
    BoardPart("TP1", "tp", "TestPoint", {"InvenTree": "UNKNOWN"}),
]


def _frame(parts=None, settings=None, target=True):
    """A loaded window; the server BOM (R1 only) already matches the board once the jumpers are out."""
    from inventree_bom.ui.main_frame import MainFrame, StartOptions

    s = settings or st.Settings(server_url="http://127.0.0.1:1", win_x=0, win_y=0)
    if target:
        s.set_last_target("t.kicad_pcb", 22)
    opts = StartOptions(
        parts=BOARD if parts is None else parts,
        board_name="t.kicad_pcb",
        client_factory=FakeClient,
        autofocus=False,
        use_lock=False,
    )
    f = MainFrame(opts, s)
    f.Show()
    f.start()
    assert pump(lambda: f.idle and not f.loading and (f.diff is not None or not target))
    return f


def _close(f):
    """Close the window."""
    f.Close()
    pump(seconds=0.1)


def _saved(f):
    """Wait for the background save, then read settings.json."""
    assert pump(lambda: f._runner.running == 0)
    return st.load()


def _labels(menu):
    """The labels of a menu."""
    return [menu.FindItemByPosition(i).GetItemLabel() for i in range(menu.GetMenuItemCount())]


def test_button_wrapper_carries_the_reason_while_the_button_is_disabled(app):
    f = _frame()
    assert f.primary.GetParent() is f.primary_wrap
    assert not f.primary.IsEnabled()  # the unmatched parts are ignored by the upload, the BOM has R1 only
    reason = "Nothing to upload: the InvenTree BOM already matches the board."
    assert f.primary_wrap.GetToolTipText() == f.primary.GetToolTipText() == reason
    assert reason in f.status_text.GetLabel() and f.status_text.GetLabel().startswith("Overwrite BOM is off")
    _close(f)


def test_button_reason_without_server_without_target_and_with_unsaved_settings(app):
    s = st.Settings(win_x=0, win_y=0)  # no server address
    f = _frame(settings=s, target=False)
    assert not f.primary.IsEnabled() and "server address and API token" in f.primary_wrap.GetToolTipText()
    _close(f)
    f = _frame(target=False)
    assert "Choose the InvenTree assembly" in f.primary_wrap.GetToolTipText()
    f.settings_page.timeout.SetValue(44)
    f.settings_page.update_dirty()
    assert "unsaved changes" in f.primary_wrap.GetToolTipText()
    _close(f)


def test_button_tooltip_says_what_will_happen_when_enabled(app):
    f = _frame(
        parts=[
            BoardPart("R1", "10k", "R", {"InvenTree": "RES-10K"}),
            BoardPart("R2", "10k", "R", {"InvenTree": "RES-10K"}),
        ]
    )
    assert f.primary.IsEnabled()
    tip = f.primary_wrap.GetToolTipText()
    assert (
        tip.startswith("Overwrites PCBA-DEMO Rev A: +0 added, ~1 changed")
        and tip == f.primary.GetToolTipText()
    )
    _close(f)


def test_ignore_removes_parts_from_the_counts_and_the_keep_default(app):
    f = _frame()
    assert [u.refs for u in f.result.unmatched] == [["JP1", "JP2"], ["TP1"]]
    assert "3 unmatched (skipped)" in f.summary.GetLabel()
    f.run_action("ignore", [next(r for r in f.all_rows if r.refs == "JP1, JP2")])
    assert [s.ref for s in f.result.ignored] == ["JP1", "JP2"]
    assert [u.refs for u in f.result.unmatched] == [["TP1"]]
    assert "1 unmatched (skipped)" in f.summary.GetLabel() and "2 ignored" in f.summary.GetLabel()
    f.run_action("ignore", [next(r for r in f.all_rows if r.refs == "TP1")])
    assert f.result.unmatched == [] and not bool(f.result.unmatched)  # the keep-existing default stays off
    assert "unmatched" not in f.summary.GetLabel() and "3 ignored" in f.summary.GetLabel()
    assert f.filter_btns[vm.FilterMode.PROBLEMS].GetLabel() == "Problems (0)"
    f._set_filter(vm.FilterMode.SKIPPED)
    assert {r.first_ref for r in f.view_rows} == {"JP1", "JP2", "TP1"}
    assert all(r.status_text == "○ Ignored" for r in f.view_rows)
    assert "ignored by you" in f.view_rows[0].note
    _close(f)


def test_ignored_parts_are_remembered_across_windows_and_can_be_undone(app):
    f = _frame()
    f.ignore_parts(["JP1", "JP2"])
    assert _saved(f).get_ignored("t.kicad_pcb") == frozenset({"JP1", "JP2"})
    _close(f)
    f2 = _frame(settings=st.load())  # a new window, settings read from disk as at a restart
    assert [s.ref for s in f2.result.ignored] == ["JP1", "JP2"] and f2.ignored_refs == {"JP1", "JP2"}
    f2._set_filter(vm.FilterMode.SKIPPED)
    ign = [r for r in f2.view_rows if r.kind is vm.RowKind.IGNORED]
    menu = f2.build_context_menu(ign[:1])
    assert "Stop ignoring JP1" in _labels(menu) and "Clear ignored parts (2)" in _labels(menu)
    f2.run_action("unignore", ign[:1])
    assert f2.ignored_refs == {"JP2"} and _saved(f2).get_ignored("t.kicad_pcb") == frozenset({"JP2"})
    f2.run_action("clear_ignored", [])
    assert f2.ignored_refs == frozenset() and f2.result.ignored == []
    assert _saved(f2).ignored_parts == {}
    _close(f2)


def test_another_board_is_not_affected_and_multi_select_labels(app):
    s = st.Settings(server_url="http://127.0.0.1:1", win_x=0, win_y=0)
    s.set_ignored("other.kicad_pcb", ["JP1"])
    f = _frame(settings=s)
    assert f.result.ignored == []  # the other board's mark does not apply here
    rows = [r for r in f.all_rows if r.kind is vm.RowKind.UNMATCHED]
    labels = _labels(f.build_context_menu(rows))
    assert "Ignore 3 parts (no part in InvenTree)" in labels
    f.run_action("ignore", rows)
    assert f.ignored_refs == {"JP1", "JP2", "TP1"}
    assert st.load().get_ignored("other.kicad_pcb") == frozenset({"JP1"}) or _saved(f)
    assert _saved(f).get_ignored("other.kicad_pcb") == frozenset({"JP1"})
    _close(f)


def test_ignoring_does_not_save_half_typed_settings(app):
    f = _frame()
    pump(until=lambda: f._runner.running == 0)
    f.settings_page.url.ChangeValue("http://127.0.0.1:2")
    f.settings_page.timeout.SetValue(50)
    f.ignore_parts(["JP1"])
    saved = _saved(f)
    assert saved.get_ignored("t.kicad_pcb") == frozenset({"JP1"})
    assert saved.server_url == "http://127.0.0.1:1" and saved.timeout_s == 15.0
    _close(f)


def test_saving_the_settings_page_keeps_the_ignored_parts(app):
    f = _frame()
    f.ignore_parts(["JP1"])
    old = f.settings
    import dataclasses

    # A Settings-page save that started before the ignore (it holds the older, empty dict) completes now.
    stale = dataclasses.replace(old, timeout_s=20.0, ignored_parts={})
    f._settings_saved(old, stale, None)
    assert f.ignored_refs == {"JP1"} and f.settings.timeout_s == 20.0
    assert _saved(f).get_ignored("t.kicad_pcb") == frozenset({"JP1"})
    _close(f)


def test_an_ignored_part_that_gets_an_id_is_uploaded_with_a_warning(app):
    s = st.Settings(server_url="http://127.0.0.1:1", win_x=0, win_y=0)
    s.set_ignored("t.kicad_pcb", ["R1"])
    f = _frame(settings=s)
    assert f.result.ignored == [] and f.result.stale_ignored == ["R1"]
    row = next(r for r in f.all_rows if r.part_pk == 1)
    assert row.has_warning and row.unignore_refs == ("R1",)
    assert "Stop ignoring R1" in _labels(f.build_context_menu([row]))
    _close(f)
