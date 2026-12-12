"""Tests for the wx-free view-model (rows, filters, banner, button state, wording)."""

from __future__ import annotations

from helpers import bp, line, part, srv
from inventree_bom.bom_model import build_lines
from inventree_bom.diff import diff_bom
from inventree_bom.inventree_api import AuthError, ConnectionFailed
from inventree_bom.models import ResolveFailure
from inventree_bom.ui import viewmodel as vm


def make_result():
    """Three matched groups, one unknown ID, one DNP and one part without a field."""
    r10k = part(1, "RES-10K", name="Resistor 10k")
    c100 = part(2, "CAP-100N", name="Capacitor 100n")
    ic = part(3, "IC-MCU", name="MCU", active=False)
    parts = [
        bp("R1", pn="RES-10K"),
        bp("R2", pn="RES-10K"),
        bp("R10", pn="RES-10K"),
        bp("C1", "100n", "C_0402", pn="CAP-100N"),
        bp("U1", "MCU", "QFP", pn="IC-MCU"),
        bp("X1", "?", "X", pn="NOPE"),
        bp("X2", "?", "X"),
        bp("R9", dnp=True, pn="RES-10K"),
    ]
    resolved = {
        "RES-10K": r10k,
        "CAP-100N": c100,
        "IC-MCU": ic,
        "NOPE": ResolveFailure("not found"),
    }
    return build_lines(parts, "PN", resolved), (r10k, c100, ic)


def test_rows_without_target():
    result, _ = make_result()
    rows = vm.build_rows(result, None)
    kinds = [(r.kind, r.status) for r in rows]
    assert (vm.RowKind.UNMATCHED, vm.RowStatus.UNMATCHED) in kinds
    inactive = next(r for r in rows if r.ipn == "IC-MCU")
    assert inactive.status is vm.RowStatus.WARNING and inactive.has_warning
    assert next(r for r in rows if r.ipn == "RES-10K").status is vm.RowStatus.READY


def test_rows_with_diff_all_kinds():
    result, (r10k, c100, ic) = make_result()
    gone = part(9, "OLD-PART", name="Old")
    server = [
        srv(1, r10k.pk, 2, "R1, R2", note="keep me"),  # quantity 3 on the board -> changed
        srv(2, c100.pk, 1, "C1"),  # same
        srv(3, gone.pk, 4, "Z1-Z4"),  # not on the board -> removed
    ]
    server[2] = type(server[2])(3, gone.pk, 4, "Z1, Z2, Z3, Z4", "", False, gone)
    diff = diff_bom(server, result.lines, target_pk=99)
    rows = vm.build_rows(result, diff)
    by_ipn = {r.ipn: r for r in rows if r.kind is not vm.RowKind.UNMATCHED}
    assert by_ipn["RES-10K"].status is vm.RowStatus.CHANGED
    assert by_ipn["RES-10K"].qty == "2 → 3"
    assert "keep me" in by_ipn["RES-10K"].note
    assert by_ipn["CAP-100N"].status is vm.RowStatus.SAME
    assert by_ipn["IC-MCU"].status is vm.RowStatus.ADDED and "⚠" in by_ipn["IC-MCU"].status_text
    assert by_ipn["OLD-PART"].status is vm.RowStatus.REMOVED
    assert by_ipn["OLD-PART"].kind is vm.RowKind.REMOVED


def test_filters_and_sort_natural_refs():
    result, _ = make_result()
    rows = vm.build_rows(result, None)
    problems = vm.filter_rows(rows, vm.FilterMode.PROBLEMS)
    assert {r.status for r in problems} == {vm.RowStatus.UNMATCHED, vm.RowStatus.WARNING}
    assert vm.filter_rows(rows, vm.FilterMode.CHANGES) == []
    assert len(vm.filter_rows(rows, vm.FilterMode.ALL)) == len(rows)
    by_ref = vm.sort_rows(rows, 4)
    firsts = [r.first_ref for r in by_ref]
    assert firsts == sorted(
        firsts, key=lambda s: (s.rstrip("0123456789"), int(s[len(s.rstrip("0123456789")) :]))
    )
    assert vm.sort_rows(rows, 4, descending=True)[0].first_ref == firsts[-1]


def test_summary_and_change_text():
    result, (r10k, *_rest) = make_result()
    text = vm.summary_text(result, 8)
    assert text == "8 parts on board · 3 BOM lines · 2 unmatched (skipped) · 1 DNP"
    diff = diff_bom([srv(1, r10k.pk, 9, "R1")], result.lines, 99)
    assert vm.change_summary(diff, 2) == "+2 added, ~1 changed, −0 removed, 2 unmatched skipped."
    assert vm.summary_text(None, 0) == ""


def test_banner_cases():
    result, (r10k, *_r) = make_result()
    empty = diff_bom([], result.lines, 99)
    full = diff_bom([srv(1, r10k.pk, 9, "R1")], result.lines, 99)
    same = diff_bom(
        [srv(1, r10k.pk, 3, "R1, R2, R10")], [next(ln for ln in result.lines if ln.part.pk == r10k.pk)], 99
    )
    kw = dict(error=None, configured=True, loading="", target_label="ASM Rev A", line_count=3)
    assert vm.banner_for(**{**kw, "error": vm.UiError("auth", "bad")}, diff=None).actions == (
        "settings",
        "retry",
    )
    assert vm.banner_for(**{**kw, "configured": False}, diff=None).actions == ("settings",)
    assert vm.banner_for(**{**kw, "loading": "Reading board"}, diff=None).text == "Reading board"
    assert "Search for the InvenTree assembly" in vm.banner_for(**{**kw, "target_label": ""}, diff=None).text
    b = vm.banner_for(**kw, diff=full)
    assert b.kind == "warn" and "ASM Rev A already has a BOM with 1 line." in b.text
    assert vm.banner_for(**kw, diff=empty).kind == "info"
    assert vm.banner_for(**kw, diff=same).kind == "ok"


def test_primary_button_states():
    result, (r10k, *_r) = make_result()
    empty = diff_bom([], result.lines, 99)
    full = diff_bom([srv(1, r10k.pk, 9, "R1")], result.lines, 99)
    same = diff_bom(
        [srv(1, r10k.pk, 3, "R1, R2, R10")], [next(ln for ln in result.lines if ln.part.pk == r10k.pk)], 99
    )
    base = dict(busy=False, uploading=False, has_result=True, has_target=True, has_error=False)
    assert vm.primary_button(**base, diff=empty) == vm.ButtonState(
        "Upload BOM", True, "Create 3 BOM lines on the assembly."
    )
    over = vm.primary_button(**base, diff=full)
    assert over.label.startswith("Overwrite BOM") and over.enabled and over.warning
    assert not vm.primary_button(**base, diff=same).enabled
    assert not vm.primary_button(**{**base, "has_target": False}, diff=None).enabled
    assert "assembly" in vm.primary_button(**{**base, "has_target": False}, diff=None).tooltip
    assert not vm.primary_button(**{**base, "busy": True}, diff=empty).enabled
    assert not vm.primary_button(**{**base, "has_error": True}, diff=empty).enabled
    assert not vm.primary_button(**{**base, "uploading": True}, diff=empty).enabled
    nothing = diff_bom([], [], 99)
    assert "matched" in vm.primary_button(**base, diff=nothing).tooltip


def test_manual_link_shows_badge_and_part_pk():
    r = part(5, "X-1", name="Linked")
    result = build_lines(
        [bp("R1", pn="missing")], "PN", {"missing": ResolveFailure("not found")}, manual_links={"missing": r}
    )
    row = vm.build_rows(result, None)[0]
    assert row.linked and row.part_pk == 5 and row.status_text.endswith("linked")


def test_rows_to_csv_neutralises_formulas():
    p = part(1, "=SUM(A1)", name="@evil")
    result = build_lines([bp("R1", pn="a")], "PN", {"a": p})
    text = vm.rows_to_csv(vm.build_rows(result, None))
    assert "'=SUM(A1)" in text and "'@evil" in text


def test_classify_error_and_names():
    assert vm.classify_error(AuthError("token no good")).kind == "auth"
    assert vm.classify_error(ConnectionFailed("down")).kind == "server"
    assert vm.classify_error(RuntimeError("boom")).kind == "other"
    p = part(22, "PCBA-DEMO", revision="A")
    assert vm.short_name(p) == "PCBA-DEMO Rev A"
    assert vm.part_web_url("http://h:1/", 22) == "http://h:1/web/part/22/"
    assert vm.rows_to_csv([]).startswith("IPN,Name")
    assert line(p, "R1").quantity == 1


def test_unchecked_rows_group_by_id_and_skip_excluded():
    parts = [
        bp("R1", pn="A"),
        bp("R2", pn="A"),
        bp("C1", "100n", "C_0402"),
        bp("R3", dnp=True, pn="A"),
        bp("FID1", exclude=True),
    ]
    rows = vm.unchecked_rows(parts, "PN")
    assert [(r.ipn, r.qty, r.status) for r in rows] == [
        ("—", "1", vm.RowStatus.UNCHECKED),
        ("A", "2", vm.RowStatus.UNCHECKED),
    ]
    assert all(r.kind is vm.RowKind.UNCHECKED and not r.is_problem for r in rows)
    assert len(vm.unchecked_rows(parts, "PN", include_dnp=True)[1].refs.split(",")) == 3


def test_ambiguous_row_names_the_candidates():
    a, b = part(22, "PCBA-DEMO", revision="A"), part(23, "PCBA-DEMO", revision="B")
    res = build_lines(
        [bp("U1", pn="PCBA-DEMO")], "PN", {"PCBA-DEMO": ResolveFailure("ambiguous IPN: 2 parts", (a, b))}
    )
    details = " ".join(vm.build_rows(res, None)[0].details)
    assert "PCBA-DEMO Rev A (pk 22)" in details and "PCBA-DEMO Rev B (pk 23)" in details
