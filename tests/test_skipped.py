"""Skipped parts: reasons, the Skipped view, explained Removed lines, include-anyway, unsaved settings."""

from __future__ import annotations

import keyring
import pytest

from helpers import bp, part, srv
from inventree_bom import settings as st
from inventree_bom.bom_model import build_lines
from inventree_bom.diff import diff_bom
from inventree_bom.models import BoardPart, ResolveFailure
from inventree_bom.sync import UploadReport, included_from
from inventree_bom.ui import viewmodel as vm

SHIELD = part(7, "SH-CAN", name="Shield can")
RES = part(1, "RES-10K", name="Resistor")
ASSY = part(99, "PCBA", assembly=True)


def _result(**kw):
    """A board with a resistor and a shield can that is excluded (or as ``kw`` says)."""
    parts = [
        bp("R1", pn="RES-10K"),
        bp("SH1", "shield", "Shield", pn="SH-CAN", exclude=kw.get("exclude", True), dnp=kw.get("dnp", False)),
    ]
    resolved = {"RES-10K": RES, "SH-CAN": SHIELD}
    return build_lines(parts, "PN", resolved, **{k: v for k, v in kw.items() if k == "force_include"})


def _diff(result):
    """Server BOM with the resistor and a shield line SH1."""
    server = [srv(1, 1, 1, "R1"), srv(2, 7, 1, "SH1")]
    return diff_bom(server, result.lines, ASSY.pk)


def test_skipped_parts_keep_their_id_and_part():
    res = _result()
    (s,) = res.skipped
    assert (s.ref, s.key, s.part, s.cause) == ("SH1", "SH-CAN", SHIELD, "excluded")
    assert [ln.part.pk for ln in res.lines] == [1]


def test_causes():
    parts = [bp("A1", dnp=True), bp("B1", in_sch=False), bp("C1", exclude=True)]
    res = build_lines(parts, "PN", {})
    assert {s.ref: s.cause for s in res.skipped} == {"A1": "dnp", "B1": "not_in_schematic", "C1": "excluded"}


def test_force_include_takes_the_part_into_the_lines_and_lists_it():
    res = _result(force_include=frozenset({"SH1"}))
    assert res.skipped == [] and [s.ref for s in res.forced] == ["SH1"]
    assert sorted(ln.part.pk for ln in res.lines) == [1, 7]
    assert _diff(res).has_changes is False  # the server line now matches


def test_force_include_without_an_id_is_unmatched():
    res = build_lines([bp("X1", exclude=True)], "PN", {}, force_include=frozenset({"X1"}))
    assert [u.refs for u in res.unmatched] == [["X1"]] and res.forced


@pytest.mark.parametrize(
    ("kw", "phrase"),
    [({"exclude": True}, "excluded from BOM"), ({"exclude": False, "dnp": True}, "DNP")],
)
def test_removed_line_is_explained_by_the_part_id(kw, phrase):
    res = _result(**kw)
    rows = vm.build_rows(res, _diff(res))
    (removed,) = [r for r in rows if r.kind is vm.RowKind.REMOVED]
    assert removed.note == f"on the board as SH1 but {phrase}"
    assert removed.include_refs == ("SH1",)
    assert "Include SH1 anyway" in " ".join(removed.details)


def test_removed_line_without_id_field_is_explained_by_reference():
    res = build_lines([bp("R1", pn="RES-10K"), bp("SH1", exclude=True)], "PN", {"RES-10K": RES})
    rows = vm.build_rows(res, diff_bom([srv(1, 1, 1, "R1"), srv(2, 7, 1, "SH1")], res.lines, 99))
    (removed,) = [r for r in rows if r.kind is vm.RowKind.REMOVED]
    assert removed.note == "SH1 on the board has no InvenTree ID field"
    assert removed.include_refs == ()  # including it would not make the line match


def test_removed_line_of_a_part_not_on_the_board_is_not_explained():
    res = build_lines([bp("R1", pn="RES-10K")], "PN", {"RES-10K": RES})
    rows = vm.build_rows(res, diff_bom([srv(1, 1, 1, "R1"), srv(2, 7, 1, "SH1", note="keep")], res.lines, 99))
    (removed,) = [r for r in rows if r.kind is vm.RowKind.REMOVED]
    assert removed.note == "keep" and not vm.removed_explanations(_diff(res), [])


def test_banner_and_confirmation_mention_the_explained_line():
    res = _result()
    diff = _diff(res)
    kw = dict(
        error=None, configured=True, loading="", target_label="PCBA", diff=diff, line_count=1,
        explained_removed=len(vm.removed_explanations(diff, res.skipped)),
    )  # fmt: skip
    assert "on the board but skipped" in vm.banner_for(**kw).text
    (line,) = vm.confirm_lines(diff, res.skipped)
    assert line.endswith("on the board as SH1 but excluded from BOM")


def test_skipped_rows_and_filters():
    parts = [bp("R1", pn="RES-10K"), bp("C1", dnp=True), bp("FID1", exclude=True), bp("L1", in_sch=False)]
    res = build_lines(parts, "PN", {"RES-10K": RES})
    rows = vm.build_rows(res, None)
    skipped = vm.skipped_rows(res)
    assert [r.first_ref for r in skipped] == ["C1", "FID1", "L1"]
    assert {r.note for r in skipped} == {"DNP (do not populate)", "excluded from BOM", "not in schematic"}
    assert all(r.status is vm.RowStatus.SKIPPED and r.status_text == "○ Skipped" for r in skipped)
    assert vm.filter_rows(rows + skipped, vm.FilterMode.ALL) == rows
    assert vm.filter_rows(rows + skipped, vm.FilterMode.PROBLEMS) == []
    assert vm.filter_rows(rows + skipped, vm.FilterMode.SKIPPED) == skipped
    text = "\n".join(skipped[1].details)
    assert "clear 'Exclude from bill of materials'" in text and "Refresh from board" in text
    assert "tick Include DNP parts" in "\n".join(skipped[0].details)
    assert "right-click" in text.lower()


def test_unmatched_rows_are_in_the_skipped_view():
    res = build_lines([bp("X1")], "PN", {})
    rows = vm.build_rows(res, None)
    assert vm.filter_rows(rows, vm.FilterMode.SKIPPED) == rows


def test_forced_parts_show_in_rows_confirmation_and_report():
    res = _result(force_include=frozenset({"SH1"}))
    diff = diff_bom([srv(1, 1, 1, "R1")], res.lines, 99)
    rows = vm.build_rows(res, diff)
    line = next(r for r in rows if r.part_pk == 7)
    assert line.undo_refs == ("SH1",) and "+included" in line.status_text
    assert "included manually" in line.note
    sk = vm.skipped_rows(res)
    assert [r.undo_refs for r in sk] == [("SH1",)] and "+ included manually" in sk[0].note
    assert vm.confirm_lines(diff, res.skipped, res.forced)[-1] == (
        "! included manually, excluded from BOM in KiCad: SH1"
    )
    assert included_from(res) == ["SH1: included manually though excluded from BOM in KiCad"]
    rep = UploadReport(included=included_from(res))
    assert "## Included manually" in rep.to_markdown()
    assert "included manually" in rep.to_csv()


def test_context_actions():
    res = build_lines([bp("C1", dnp=True), bp("X1"), bp("R1", pn="RES-10K")], "PN", {"RES-10K": RES})
    rows = vm.build_rows(res, None)
    sk = vm.skipped_rows(res)
    assert [a.action for a in vm.context_actions(sk, False)] == ["include", "ignore", "copy"]
    assert vm.context_actions(sk, False)[0].label == "Include in this upload anyway"
    unmatched = [r for r in rows if r.kind is vm.RowKind.UNMATCHED]
    (link, _ignore, _copy) = vm.context_actions(unmatched, False)
    assert link.action == "link" and not link.enabled and "Settings" in link.hint
    assert vm.context_actions(unmatched, True)[0].enabled
    assert vm.context_actions([], True) == []
    many = vm.skipped_rows(build_lines([bp("A1", dnp=True), bp("A2", dnp=True)], "PN", {}))
    assert vm.context_actions(many, True)[0].label == "Include 2 parts in this upload anyway"
    forced = vm.skipped_rows(_result(force_include=frozenset({"SH1"})))
    assert [a.action for a in vm.context_actions(forced, True)] == ["undo", "copy"]


# ------------------------------------------------------------------------------------------- the window

wx = pytest.importorskip("wx")

from test_ui_smoke import FakeClient, MemoryKeyring, pump  # noqa: E402


class ShieldClient(FakeClient):
    """FakeClient that knows a shield part and records which IDs it was asked for."""

    asked: list[str] = []

    def resolve(self, keys):
        ShieldClient.asked = list(keys)
        shield = part(7, "SH-CAN", name="Shield can")
        return {
            k: (self.res if k == "RES-10K" else shield if k == "SH-CAN" else ResolveFailure("not found"))
            for k in keys
        }

    def get_bom(self, pk):
        return [srv(1, 1, 1, "R1"), srv(2, 7, 1, "SH1")]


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
    """Private settings folder and keyring with a token."""
    monkeypatch.setenv(st.CONFIG_DIR_ENV, str(tmp_path / "cfg"))
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    st.set_token("http://127.0.0.1:1", "fake-token-value")
    yield
    keyring.set_keyring(old)


def _frame(parts=None, client=ShieldClient):
    """A loaded window on a board with a resistor, an excluded shield can and a DNP part."""
    from inventree_bom.ui.main_frame import MainFrame, StartOptions

    parts = parts or [
        BoardPart("R1", "10k", "R_0603", {"InvenTree": "RES-10K"}),
        BoardPart("SH1", "shield", "Shield", {"InvenTree": "SH-CAN"}, exclude_from_bom=True),
        BoardPart("D9", "diode", "D", {"InvenTree": "RES-10K"}, dnp=True),
        BoardPart("FID1", "fid", "F", {}, exclude_from_bom=True),
    ]
    s = st.Settings(server_url="http://127.0.0.1:1", win_x=0, win_y=0)
    s.set_last_target("t.kicad_pcb", 22)
    f = MainFrame(
        StartOptions(parts=parts, board_name="t.kicad_pcb", client_factory=client, autofocus=False), s
    )
    f.Show()
    f.start()
    assert pump(lambda: f.idle and not f.loading and f.diff is not None)
    return f


def _close(f):
    """Close the window."""
    f.Close()
    pump(seconds=0.1)


def _toggle(box, value):
    """Set a checkbox and send the click event."""
    box.SetValue(value)
    box.GetEventHandler().ProcessEvent(wx.CommandEvent(wx.wxEVT_CHECKBOX, box.GetId()))
    pump(seconds=0.05)


def test_skipped_ids_are_resolved_too(app):
    f = _frame()
    assert "SH-CAN" in ShieldClient.asked
    _close(f)


def test_skipped_filter_lists_every_skipped_part_with_reason(app):
    f = _frame()
    btn = f.filter_btns[vm.FilterMode.SKIPPED]
    assert btn.GetLabel() == "Skipped (3)"  # SH1, D9, FID1 (nothing unmatched)
    f._set_filter(vm.FilterMode.SKIPPED)
    assert [r.first_ref for r in f.view_rows] == ["D9", "FID1", "SH1"]
    f.list.Select(f.view_rows.index(next(r for r in f.view_rows if r.first_ref == "SH1")))
    pump(seconds=0.2)
    assert "Exclude from bill of materials" in f.details.GetValue()
    f._set_filter(vm.FilterMode.ALL)
    assert all(r.kind is not vm.RowKind.SKIPPED for r in f.view_rows)
    _close(f)


def test_removed_line_is_explained_and_can_be_included_from_the_menu(app):
    f = _frame()
    removed = next(r for r in f.all_rows if r.kind is vm.RowKind.REMOVED)
    assert removed.note == "on the board as SH1 but excluded from BOM"
    assert "skipped" in f.banner.text
    menu = f.build_context_menu([removed])
    labels = [menu.FindItemByPosition(i).GetItemLabel() for i in range(menu.GetMenuItemCount())]
    assert "Include SH1 anyway" in labels and "Copy reference" in labels
    f.run_action("include", [removed])
    assert f.forced_refs == {"SH1"}
    assert not any(r.kind is vm.RowKind.REMOVED for r in f.all_rows)
    assert f.diff.counts["unchanged"] == 2 and not f.diff.has_changes
    included = next(r for r in f.all_rows if r.undo_refs)
    assert "+included" in included.status_text
    f.run_action("undo", [included])
    assert f.forced_refs == set() and any(r.kind is vm.RowKind.REMOVED for r in f.all_rows)
    _close(f)


def test_include_several_skipped_rows_at_once_and_refresh_keeps_only_present_parts(app):
    f = _frame()
    f._set_filter(vm.FilterMode.SKIPPED)
    f.include_parts(["D9", "FID1"])
    assert {r.refs for r in f.skipped_rows if r.undo_refs} == {"D9", "FID1"}
    assert f.result.forced and [s.ref for s in f.result.skipped] == ["SH1"]
    assert f.result.unmatched[0].refs == ["FID1"]  # no ID: included, but unmatched
    # A refresh from a board that lost D9 forgets it.
    f._board_read(f._load_gen, (None, [p for p in f.parts if p.ref != "D9"]))
    assert f.forced_refs == {"FID1"}
    _close(f)


def test_context_menu_opens_from_the_keyboard(app):
    f = _frame()
    f._set_filter(vm.FilterMode.SKIPPED)
    f.list.Select(0)
    pump(seconds=0.1)
    shown = []
    f.list.PopupMenu = lambda menu, pos=None: shown.append(
        [menu.FindItemByPosition(i).GetItemLabel() for i in range(menu.GetMenuItemCount())]
    )
    ev = wx.ContextMenuEvent(wx.wxEVT_CONTEXT_MENU, f.list.GetId(), wx.DefaultPosition)
    f.list.GetEventHandler().ProcessEvent(ev)
    assert shown and shown[0][0] == "Include in this upload anyway"
    _close(f)


def test_link_item_is_disabled_with_a_hint_while_linking_is_off(app):
    f = _frame([BoardPart("X1", "?", "X", {"InvenTree": "UNKNOWN"})])
    row = next(r for r in f.all_rows if r.kind is vm.RowKind.UNMATCHED)
    menu = f.build_context_menu([row])
    item = next(
        menu.FindItemByPosition(i)
        for i in range(menu.GetMenuItemCount())
        if "Link" in menu.FindItemByPosition(i).GetItemLabel()
    )
    assert not item.IsEnabled() and "Settings" in item.GetHelp()
    _close(f)


def test_option_applies_and_is_saved_at_once(app):
    f = _frame()
    assert [r.first_ref for r in f.skipped_rows if r.note.startswith("DNP")] == ["D9"]
    _toggle(f.settings_page.dnp, True)
    assert f.settings.include_dnp is True
    assert st.load().include_dnp is True  # saved without pressing Save settings (after the worker ran)
    assert f.filter_btns[vm.FilterMode.SKIPPED].GetLabel() == "Skipped (2)"
    assert "1 DNP" not in f.summary.GetLabel() and "DNP" not in f.summary.GetLabel()
    res_line = next(r for r in f.all_rows if r.part_pk == 1)
    assert res_line.refs == "D9, R1" and res_line.qty.endswith("2")  # the DNP part is a BOM line member now
    _close(f)


def test_option_toggle_does_not_save_other_unsaved_edits(app):
    f = _frame()
    pump(until=lambda: f._runner.running == 0)
    f.settings_page.url.ChangeValue("http://127.0.0.1:2")
    _toggle(f.settings_page.compress, True)
    pump(until=lambda: f._runner.running == 0)
    saved = st.load()
    assert saved.compress_references is True and saved.server_url == "http://127.0.0.1:1"
    assert f.settings.server_url == "http://127.0.0.1:1"
    _close(f)


def test_unsaved_hint_and_banner(app):
    f = _frame()
    sp = f.settings_page
    assert sp.dirty_label.GetLabel() == "" and not f.unsaved_banner.IsShown()
    sp.timeout.SetValue(40)
    sp.update_dirty()
    assert "Unsaved changes" in sp.dirty_label.GetLabel() and "timeout" in sp.dirty_label.GetLabel()
    assert f.unsaved_banner.IsShown() and "unsaved changes" in f.unsaved_banner.text
    f._on_banner_action("settings_back")
    assert f.notebook.GetSelection() == 1
    sp.timeout.SetValue(int(f.settings.timeout_s))
    sp.update_dirty()
    assert sp.dirty_label.GetLabel() == "" and not f.unsaved_banner.IsShown()
    sp.token.SetValue("typed-token")
    assert "API token" in sp.dirty_label.GetLabel()
    _close(f)


def test_apply_puts_included_parts_into_the_report():
    from inventree_bom.sync import apply

    class Writer:
        """A client that accepts every write."""

        def create_bom_item(self, *a, **k):
            """Pretend to create."""

        def update_bom_item(self, *a, **k):
            """Pretend to update."""

        def delete_bom_item(self, *a):
            """Pretend to delete."""

    res = _result(force_include=frozenset({"SH1"}))
    diff = diff_bom([srv(1, 1, 1, "R1")], res.lines, 99)
    report = apply(Writer(), 99, diff, bom_result=res)
    assert report.included == ["SH1: included manually though excluded from BOM in KiCad"]
