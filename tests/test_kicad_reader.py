import sys
import types

import pytest

from inventree_bom import kicad_reader
from inventree_bom.kicad_reader import board_path, parts_from_footprints


class FakeField:
    """Stands in for kipy's Field."""

    def __init__(self, name, value):
        self.name = name
        self.text = types.SimpleNamespace(value=value)


def fake_fp(ref, value, lib, name, fields=(), dnp=False, excl=False, not_in_sch=False, extra_items=()):
    return types.SimpleNamespace(
        reference_field=FakeField("Reference", ref),
        value_field=FakeField("Value", value),
        definition=types.SimpleNamespace(
            id=types.SimpleNamespace(library=lib, name=name),
            items=[FakeField(n, v) for n, v in fields] + list(extra_items),
        ),
        attributes=types.SimpleNamespace(
            do_not_populate=dnp, exclude_from_bill_of_materials=excl, not_in_schematic=not_in_sch
        ),
    )


def test_mapping():
    fps = [
        fake_fp("R1", "10k", "Resistor_SMD", "R_0603_1608Metric", [("PN", "RES-10K"), ("MPN", "X1")]),
        fake_fp(
            "TP1",
            "",
            "",
            "TestPoint",
            dnp=True,
            excl=True,
            not_in_sch=True,
            extra_items=[object()],
            fields=[("", "unnamed")],
        ),
    ]
    a, b = parts_from_footprints(fps, field_type=FakeField)
    assert (a.ref, a.value, a.footprint) == ("R1", "10k", "Resistor_SMD:R_0603_1608Metric")
    assert a.fields == {"PN": "RES-10K", "MPN": "X1"}
    assert a.dnp is False and a.exclude_from_bom is False and a.in_schematic is True
    assert b.footprint == "TestPoint" and b.fields == {}  # unnamed field and foreign items skipped
    assert b.dnp and b.exclude_from_bom and not b.in_schematic


def test_board_path():
    doc = types.SimpleNamespace(board_filename="b.kicad_pcb", project=types.SimpleNamespace(path="C:/proj"))
    assert board_path(types.SimpleNamespace(document=doc)).replace("\\", "/") == "C:/proj/b.kicad_pcb"
    doc.project.path = ""
    assert board_path(types.SimpleNamespace(document=doc)) == "b.kicad_pcb"
    doc.board_filename = ""
    assert board_path(types.SimpleNamespace(document=doc)) is None
    assert board_path(object()) is None


def test_when_ready_retries_busy_then_raises(monkeypatch):
    from kipy.errors import ApiError
    from kipy.proto.common import ApiStatusCode

    monkeypatch.setattr(kicad_reader.time, "sleep", lambda s: None)
    err = (
        ApiError("busy", code=ApiStatusCode.AS_BUSY)
        if "code" in ApiError.__init__.__code__.co_varnames
        else None
    )
    if err is None:
        pytest.skip("ApiError signature differs in this kipy version")
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise err
        return "ok"

    assert kicad_reader.when_ready(flaky) == "ok" and calls["n"] == 3
    with pytest.raises(kicad_reader.KiCadBusyError, match="busy"):
        kicad_reader.when_ready(lambda: (_ for _ in ()).throw(err), wait=0)


def test_connect_errors(monkeypatch):
    class Boom:
        def __init__(self, **kw):
            raise OSError("no socket")

    fake = types.ModuleType("kipy")
    fake.KiCad = Boom
    monkeypatch.setitem(sys.modules, "kipy", fake)
    with pytest.raises(kicad_reader.KiCadConnectionError, match="Enable KiCad API"):
        kicad_reader.connect()

    class Old:
        def __init__(self, **kw):
            pass

        def get_version(self):
            return types.SimpleNamespace(major=9, minor=0)

    fake.KiCad = Old
    with pytest.raises(kicad_reader.KiCadConnectionError, match="KiCad 9.0 found"):
        kicad_reader.connect()
