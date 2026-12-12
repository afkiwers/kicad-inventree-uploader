import csv
import io

from helpers import bp, line, part, srv
from inventree_bom.bom_model import build_lines
from inventree_bom.diff import diff_bom
from inventree_bom.inventree_api import ServerError, ValidationError
from inventree_bom.models import ResolveFailure
from inventree_bom.sync import apply, csv_safe

TARGET = 100
R, C, U, N = part(1, "RES"), part(2, "CAP"), part(3, "IC"), part(4, "NEW")


class FakeClient:
    """Records calls; ``fail`` maps (action, id) to an exception."""

    def __init__(self, fail=None, on_call=None):
        self.calls = []
        self.fail = fail or {}
        self.on_call = on_call

    def _do(self, action, key, record):
        self.calls.append(record)
        if self.on_call:
            self.on_call(len(self.calls))
        if (action, key) in self.fail:
            raise self.fail[(action, key)]

    def create_bom_item(self, part, sub_part, quantity, reference, note=""):
        self._do("create", sub_part, ("create", part, sub_part, quantity, reference))

    def update_bom_item(self, pk, **fields):
        self._do("update", pk, ("update", pk, fields))

    def delete_bom_item(self, pk):
        self._do("delete", pk, ("delete", pk))

    def validate_bom(self, part_pk):
        self.calls.append(("validate", part_pk))
        return {"pending": False}


def mixed_diff():
    server = [srv(10, 1, 2, "R1, R2", note="keep me"), srv(11, 2, 1, "C1"), srv(12, 3, 1, "U1")]
    board = [line(R, "R1", "R2", "R3"), line(C, "C1"), line(N, "X1")]
    return diff_bom(server, board, TARGET)


def test_order_updates_creates_deletes_and_validate():
    c = FakeClient()
    rep = apply(c, TARGET, mixed_diff(), validate=True)
    assert [x[0] for x in c.calls] == ["update", "create", "delete", "validate"]
    assert c.calls[1] == ("create", TARGET, 4, 1, "X1")
    assert c.calls[2] == ("delete", 12)
    assert (
        rep.ok and rep.validated and rep.summary() == "1 created, 1 updated, 1 deleted, 1 unchanged, 0 failed"
    )


def test_patch_only_changed_fields():
    c = FakeClient()
    apply(c, TARGET, mixed_diff())
    assert c.calls[0] == ("update", 10, {"quantity": 3, "reference": "R1, R2, R3"})
    d = diff_bom([srv(10, 1, 2, "R1, R2")], [line(R, "R1", "R3")], TARGET)  # quantity same, set differs
    c = FakeClient()
    apply(c, TARGET, d)
    assert c.calls == [("update", 10, {"reference": "R1, R3"})]
    d = diff_bom([srv(10, 1, 2, "R1, R2")], [line(R, "R1", "R2", "R3")], TARGET)
    d2 = diff_bom([srv(10, 1, 3, "R1, R2, R3")], [line(R, "R1", "R2")], TARGET)
    c = FakeClient()
    apply(c, TARGET, d2)
    assert c.calls == [("update", 10, {"quantity": 2, "reference": "R1, R2"})]
    assert d.changed  # (sanity)


def test_partial_failure_continues_and_skips_validation():
    c = FakeClient(fail={("create", 4): ValidationError({"sub_part": ["bad"]})})
    rep = apply(c, TARGET, mixed_diff(), validate=True)
    assert [x[0] for x in c.calls] == ["update", "create", "delete"]  # delete still ran, no validate
    assert len(rep.failed) == 1 and rep.failed[0].message == "sub_part: bad"
    assert len(rep.updated) == 1 and len(rep.deleted) == 1 and not rep.ok
    assert rep.validated is None


def test_cancel_midway_reports_not_done():
    state = {"n": 0}
    c = FakeClient(on_call=lambda n: state.update(n=n))
    rep = apply(c, TARGET, mixed_diff(), cancel=lambda: state["n"] >= 1, validate=True)
    assert [x[0] for x in c.calls] == ["update"]
    assert rep.cancelled and len(rep.not_done) == 2 and rep.validated is None
    assert {s.action for s in rep.not_done} == {"create", "delete"}
    assert "cancelled" in rep.summary()


def test_cancel_before_start_does_nothing():
    c = FakeClient()
    rep = apply(c, TARGET, mixed_diff(), cancel=lambda: True)
    assert not c.calls and len(rep.not_done) == 3


def test_progress_called_per_step():
    seen = []
    apply(FakeClient(), TARGET, mixed_diff(), progress=lambda d, t, s: seen.append((d, t)))
    assert seen == [(1, 3), (2, 3), (3, 3)]


def test_first_upload_only_creates():
    c = FakeClient()
    rep = apply(c, TARGET, diff_bom([], [line(R, "R1"), line(C, "C1")], TARGET))
    assert [x[0] for x in c.calls] == ["create", "create"] and len(rep.created) == 2


def test_validation_failure_recorded():
    class Bad(FakeClient):
        def validate_bom(self, part_pk):
            raise ServerError("boom")

    rep = apply(Bad(), TARGET, diff_bom([], [line(R, "R1")], TARGET), validate=True)
    assert rep.validated is False and rep.validate_message == "boom"


def test_skipped_passed_from_bom_result():
    res = build_lines(
        [bp("R1", pn="NOPE"), bp("R2", pn="RES", dnp=True)],
        "PN",
        {"NOPE": ResolveFailure("not found"), "RES": R},
    )
    rep = apply(FakeClient(), TARGET, diff_bom([], [], TARGET), bom_result=res)
    assert rep.skipped == ["R1 (NOPE): not found", "R2: DNP (do not populate)"]


def test_markdown_and_csv_content():
    c = FakeClient(fail={("create", 4): ValidationError({"quantity": ["Invalid value"]})})
    res = build_lines([bp("R9", pn="NOPE")], "PN", {"NOPE": ResolveFailure("not found")})
    rep = apply(c, TARGET, mixed_diff(), bom_result=res, target_label="PCBA-DEMO | A")
    md = rep.to_markdown()
    assert "PCBA-DEMO | A" in md and "failed: quantity: Invalid value" in md and "Not uploaded" in md
    rows = list(csv.reader(io.StringIO(rep.to_csv())))
    assert rows[0] == ["action", "part", "quantity", "reference", "status", "message"]
    assert any(r[0] == "create" and r[4] == "failed" for r in rows)
    assert any(r[4] == "unchanged" for r in rows) and any(r[4] == "skipped" for r in rows)


def test_csv_injection_escaped():
    evil = part(7, '=HYPERLINK("http://x")', name="+cmd|' /C calc'!A0")
    rep = apply(FakeClient(), TARGET, diff_bom([], [line(evil, "@A1", "-B2")], TARGET))
    text = rep.to_csv()
    for cell in (c for r in csv.reader(io.StringIO(text)) for c in r):
        assert cell[:1] not in ("=", "+", "-", "@", "\t", "\r")
    assert "'=HYPERLINK" in text
    assert csv_safe("=1+1") == "'=1+1" and csv_safe("plain") == "plain" and csv_safe("") == ""


def test_markdown_escapes_pipes():
    odd = part(8, "A|B")
    md = apply(FakeClient(), TARGET, diff_bom([], [line(odd, "R1")], TARGET)).to_markdown()
    assert "A\\|B" in md
