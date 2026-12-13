from helpers import line, part, srv
from inventree_bom.diff import DiffKind, diff_bom
from inventree_bom.models import BomLine

TARGET = 100
R = part(1, "RES")
C = part(2, "CAP")
U = part(3, "IC")


def test_first_upload_all_added():
    d = diff_bom([], [line(R, "R1", "R2"), line(C, "C1")], TARGET)
    assert d.is_empty_server and d.counts["added"] == 2 and d.has_changes
    assert {e.sub_part: (e.quantity, e.reference) for e in d.added} == {1: (2, "R1, R2"), 2: (1, "C1")}


def test_all_unchanged_when_nothing_differs():
    d = diff_bom([srv(10, 1, 2, "R1, R2")], [line(R, "R2", "R1")], TARGET)
    assert d.counts == {"added": 0, "removed": 0, "changed": 0, "unchanged": 1, "errors": 0, "inherited": 0}
    assert not d.has_changes and not d.is_empty_server


def test_added_removed_changed():
    server = [srv(10, 1, 2, "R1, R2"), srv(11, 2, 1, "C1"), srv(12, 3, 1, "U1")]
    board = [line(R, "R1", "R2", "R3"), line(C, "C1"), line(part(4, "NEW"), "X1")]
    d = diff_bom(server, board, TARGET)
    assert [e.sub_part for e in d.added] == [4]
    assert [e.sub_part for e in d.removed] == [3] and d.removed[0].message == "not on the board"
    assert [(e.sub_part, e.changed_fields) for e in d.changed] == [(1, ("quantity", "reference"))]
    assert [e.sub_part for e in d.unchanged] == [2]


def test_reference_set_equivalence_not_text():
    # "R1-R3" on the server equals R1, R2, R3 on the board: unchanged
    d = diff_bom([srv(10, 1, 3, "R1-R3")], [line(R, "R1", "R2", "R3")], TARGET)
    assert d.counts["unchanged"] == 1
    # same quantity but a different set -> reference only
    d = diff_bom([srv(10, 1, 3, "R1, R2, R4")], [line(R, "R1", "R2", "R3")], TARGET)
    assert d.changed[0].changed_fields == ("reference",)


def test_quantity_only_change():
    d = diff_bom([srv(10, 1, 2, "R1, R2")], [line(R, "R1", "R2")], TARGET)
    assert not d.changed
    d = diff_bom([srv(10, 1, 3, "R1, R2")], [line(R, "R1", "R2")], TARGET)
    assert d.changed[0].changed_fields == ("quantity",)


def test_compress_option_changes_written_text_only():
    board = [line(R, "R1", "R2", "R3")]
    assert diff_bom([], board, TARGET).added[0].reference == "R1, R2, R3"
    assert diff_bom([], board, TARGET, compress=True).added[0].reference == "R1-R3"


def test_inherited_listed_apart_and_never_removed():
    inherited = srv(50, 9, 1, "J1", inherited=True)
    d = diff_bom([inherited, srv(10, 1, 1, "R1")], [line(R, "R1")], TARGET)
    assert d.inherited == [inherited] and not d.removed and d.counts["unchanged"] == 1
    assert d.server_line_count == 1
    # a server with only inherited lines counts as empty (first upload)
    assert diff_bom([inherited], [line(R, "R1")], TARGET).is_empty_server


def test_inherited_same_subpart_does_not_match_board_line():
    # the board wants part 9 itself: it is added to the target even though a template provides it
    d = diff_bom([srv(50, 9, 1, "J1", inherited=True)], [line(part(9, "CON"), "J1")], TARGET)
    assert [e.sub_part for e in d.added] == [9]


def test_duplicate_server_lines_first_kept_rest_removed():
    server = [srv(10, 1, 2, "R1, R2"), srv(11, 1, 1, "R3"), srv(12, 1, 1, "R4")]
    d = diff_bom(server, [line(R, "R1", "R2")], TARGET)
    assert d.counts["unchanged"] == 1
    assert [e.server.pk for e in d.removed] == [11, 12]
    assert all("duplicate" in e.message for e in d.removed)


def test_recursive_board_line_is_error():
    d = diff_bom([], [line(part(TARGET, "SELF", assembly=True), "X1"), line(R, "R1")], TARGET)
    assert [e.kind for e in d.errors] == [DiffKind.ERROR] and "itself" in d.errors[0].message
    assert [e.sub_part for e in d.added] == [1]


def test_duplicate_board_part_is_error():
    d = diff_bom([], [line(R, "R1"), line(R, "R2")], TARGET)
    assert len(d.added) == 1 and len(d.errors) == 1


def test_unmatched_board_lines_ignored():
    d = diff_bom([], [BomLine(None, "X", ["R1"])], TARGET)
    assert not d.has_changes and not d.errors


def test_server_line_with_empty_reference_changes_when_board_has_refs():
    d = diff_bom([srv(10, 1, 1, "")], [line(R, "R1")], TARGET)
    assert d.changed[0].changed_fields == ("reference",)
