import pytest

from helpers import bp, part
from inventree_bom.bom_model import (
    build_lines,
    compress_refs,
    expand_refs,
    field_names,
    plain_refs,
    ref_set,
)
from inventree_bom.models import BomLine, PartInfo, ResolveFailure, natural_key

R10K = part(1, "RES-10K")
C100 = part(2, "CAP-100N")


def test_natural_sort():
    assert sorted(["R10", "R2", "R1", "C3", "r11"], key=natural_key) == ["C3", "R1", "R2", "R10", "r11"]


@pytest.mark.parametrize(
    "refs, expected",
    [
        (["R1", "R2", "R3", "R5"], "R1-R3, R5"),
        (["R1", "R2"], "R1, R2"),
        (["R3", "R1", "R2"], "R1-R3"),
        (["R9", "R10", "R11", "R12"], "R9-R12"),
        (["R1", "R2", "R3", "C1", "C2", "C3"], "C1-C3, R1-R3"),
        (["R1", "R2", "C3"], "C3, R1, R2"),
        (["TP1", "TP2", "TP3", "TP5", "TP6"], "TP1-TP3, TP5, TP6"),
        (["J1", "SW", "J2", "J3"], "J1-J3, SW"),
        (["R1", "R1", "R2", "R3"], "R1-R3"),
        ([], ""),
    ],
)
def test_compress_refs(refs, expected):
    assert compress_refs(refs) == expected


def test_plain_refs_natural_order():
    assert plain_refs(["R10", "R2", "R1"]) == "R1, R2, R10"


@pytest.mark.parametrize(
    "refs", [["R1", "R2", "R3", "R5", "R10", "R11", "R12"], ["C1"], ["U1", "U2"], ["A-1", "R2"]]
)
def test_compress_roundtrip(refs):
    assert ref_set(compress_refs(refs)) == frozenset(refs)


def test_expand_and_ref_set_equivalence():
    assert ref_set("R1-R3") == ref_set("R1, R2, R3") == ref_set("R3,R2 R1") == frozenset({"R1", "R2", "R3"})
    assert expand_refs("R1-R3, C5") == ["R1", "R2", "R3", "C5"]
    assert expand_refs("A-1") == ["A-1"]  # not a same-prefix range
    assert expand_refs("R3-R1") == ["R3-R1"]  # descending: kept literally
    assert expand_refs("") == []
    assert expand_refs("R01-R03") == ["R01", "R02", "R03"]


def test_field_names_sorted_unique_case_insensitive_order():
    parts = [bp("R1", Zeta="1", PN="x"), bp("R2", alpha="2", PN="y")]
    assert field_names(parts) == ["alpha", "PN", "Zeta"]


def test_groups_by_part_and_sorts_refs():
    parts = [bp("R10", pn="RES-10K"), bp("R2", pn="RES-10K"), bp("C1", "100n", "C_0402", pn="CAP-100N")]
    res = build_lines(parts, "PN", {"RES-10K": R10K, "CAP-100N": C100})
    assert [ln.part.pk for ln in res.lines] == [2, 1]  # C1 sorts before R2
    r = res.lines[1]
    assert r.refs == ["R2", "R10"] and r.quantity == 2 and r.reference == "R2, R10"
    assert not res.unmatched and not res.skipped and not res.warnings


def test_field_lookup_case_insensitive_and_blank_is_missing():
    parts = [
        bp("R1", pn=None, pn_x=""),
        bp("R2", **{"inventree": "  RES-10K "}),
        bp("R3", **{"INVENTREE": "   "}),
    ]
    res = build_lines(parts, "InvenTree", {"RES-10K": R10K})
    assert [ln.refs for ln in res.lines] == [["R2"]]
    reasons = {tuple(u.refs): u.reason for u in res.unmatched}
    assert reasons == {("R1", "R3"): "no InvenTree field"}  # same value+footprint: one group


def test_skip_rules():
    parts = [
        bp("R1", pn="RES-10K"),
        bp("R2", pn="RES-10K", dnp=True),
        bp("R3", pn="RES-10K", exclude=True),
        bp("R4", pn="RES-10K", in_sch=False),
        bp("R5", pn="RES-10K", dnp=True, exclude=True),
    ]
    res = build_lines(parts, "PN", {"RES-10K": R10K})
    assert res.lines[0].refs == ["R1"]
    assert {s.ref: s.reason for s in res.skipped} == {
        "R2": "DNP (do not populate)",
        "R3": "excluded from BOM",
        "R4": "not in schematic",
        "R5": "excluded from BOM",
    }
    res = build_lines(parts, "PN", {"RES-10K": R10K}, include_dnp=True)
    assert res.lines[0].refs == ["R1", "R2"]  # DNP included; excluded / not-in-schematic never
    assert {s.ref for s in res.skipped} == {"R3", "R4", "R5"}


def test_unmatched_reasons_and_grouping():
    parts = [
        bp("R1", pn="NOPE"),
        bp("R2", pn="NOPE"),
        bp("R3", pn="PCBA-DEMO"),
        bp("R4", "1k", "R_0402"),
        bp("R5", "1k", "R_0402"),
        bp("R6", "2k", "R_0402"),
    ]
    resolved = {"NOPE": ResolveFailure("not found"), "PCBA-DEMO": ResolveFailure("ambiguous IPN: 2 parts")}
    res = build_lines(parts, "PN", resolved)
    assert not res.lines
    by = {u.group_id: u for u in res.unmatched}
    assert by["NOPE"].refs == ["R1", "R2"] and by["NOPE"].reason == "not found"
    assert by["PCBA-DEMO"].reason == "ambiguous IPN: 2 parts"
    assert by["1k | R_0402"].refs == ["R4", "R5"] and by["1k | R_0402"].reason == "no PN field"
    assert by["2k | R_0402"].refs == ["R6"]


def test_key_missing_from_resolved_is_not_found():
    res = build_lines([bp("R1", pn="X")], "PN", {})
    assert res.unmatched[0].reason == "not found"


def test_manual_links_make_unmatched_matched():
    parts = [bp("R1", pn="OLD-IPN"), bp("R2", pn="RES-10K"), bp("R3", "1k", pn=None)]
    resolved = {"OLD-IPN": ResolveFailure("not found"), "RES-10K": R10K}
    res = build_lines(parts, "PN", resolved, manual_links={"OLD-IPN": R10K, "1k | R_0603": C100})
    by_pk = {ln.part.pk: ln for ln in res.lines}
    assert by_pk[1].refs == ["R1", "R2"] and by_pk[1].linked_manually  # merged with the auto-matched line
    assert by_pk[2].refs == ["R3"] and by_pk[2].linked_manually
    assert not res.unmatched


def test_warnings_for_value_footprint_inactive_and_non_component():
    inactive = part(3, "OLD", active=False)
    asm = part(4, "ASM", component=False, assembly=True)
    parts = [
        bp("R1", "10k", "R_0603", pn="RES-10K"),
        bp("R2", "10K", "R_0402", pn="RES-10K"),
        bp("R3", pn="OLD"),
        bp("R4", pn="ASM"),
    ]
    res = build_lines(parts, "PN", {"RES-10K": R10K, "OLD": inactive, "ASM": asm})
    by_pk = {ln.part.pk: ln for ln in res.lines}
    assert any("different values" in w and "10k" in w and "10K" in w for w in by_pk[1].warnings)
    assert any("different footprints" in w for w in by_pk[1].warnings)
    assert by_pk[3].warnings == ["part is inactive in InvenTree"]
    assert by_pk[4].warnings == ["part is not marked as a component in InvenTree"]


def test_two_keys_for_same_part_merge():
    res = build_lines(
        [bp("R1", pn="RES-10K"), bp("R2", pn="res-10k")], "PN", {"RES-10K": R10K, "res-10k": R10K}
    )
    assert len(res.lines) == 1 and res.lines[0].refs == ["R1", "R2"] and res.lines[0].key == "RES-10K"


def test_duplicate_designator_warning():
    res = build_lines([bp("R1", pn="RES-10K"), bp("R1", pn="RES-10K")], "PN", {"RES-10K": R10K})
    assert any("R1" in w for w in res.warnings)


def test_bomline_quantity_and_reference():
    ln = BomLine(R10K, "RES-10K", ["R10", "R2"])
    assert ln.quantity == 2 and ln.reference == "R2, R10"


def test_partinfo_from_api_and_label():
    p = PartInfo.from_api(
        {
            "pk": 22,
            "name": "PCBA Demo Board",
            "IPN": "PCBA-DEMO",
            "revision": "A",
            "active": True,
            "assembly": True,
            "component": False,
            "thumbnail": "/x.png",
            "full_name": "PCBA-DEMO | PCBA Demo Board | A",
            "description": None,
        }
    )
    assert p.label == "PCBA-DEMO · PCBA Demo Board · Rev A" and p.assembly and p.description == ""
    bare = PartInfo.from_api({"pk": 5, "name": "x", "IPN": None})
    assert bare.label == "x" and bare.ipn == ""


def test_ambiguous_failure_carries_candidates_to_the_unmatched_line():
    a, b = part(22, "PCBA-DEMO", revision="A"), part(23, "PCBA-DEMO", revision="B")
    res = build_lines(
        [bp("U1", pn="PCBA-DEMO")], "PN", {"PCBA-DEMO": ResolveFailure("ambiguous IPN: 2 parts", (a, b))}
    )
    assert res.unmatched[0].candidates == (a, b)
