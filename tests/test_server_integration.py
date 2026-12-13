"""Integration tests against the dev InvenTree (dev/docker-compose.yml, seeded by dev/seed.py).

Tests that write use a scratch assembly of their own (``TEST-ASSY-<uuid>``) and remove it afterwards.
"""

import uuid

import pytest

from helpers import bp
from inventree_bom.bom_model import build_lines
from inventree_bom.diff import diff_bom
from inventree_bom.inventree_api import AuthError, InvenTreeClient, NotFoundError, ValidationError
from inventree_bom.models import PartInfo, ResolveFailure
from inventree_bom.sync import apply

pytestmark = pytest.mark.server


@pytest.fixture
def client(inventree_server):
    url, token = inventree_server
    return InvenTreeClient(url, token)


@pytest.fixture
def scratch(client):
    """A throw-away active assembly; removed (with its BOM lines) after the test."""
    ipn = f"TEST-ASSY-{uuid.uuid4().hex[:8]}"
    category = client._request("GET", "/api/part/22/")["category"]
    pk = client._request(
        "POST",
        "/api/part/",
        json={
            "name": "scratch assembly",
            "IPN": ipn,
            "description": "test",
            "category": category,
            "assembly": True,
            "component": False,
            "active": True,
        },
    )["pk"]
    yield client.get_part(pk)
    for item in client.get_bom(pk):
        client.delete_bom_item(item.pk)
    client._request("PATCH", f"/api/part/{pk}/", json={"active": False})  # must be inactive to be deleted
    client._request("DELETE", f"/api/part/{pk}/")


def test_server_info_and_whoami(client):
    info = client.server_info()
    assert info["version"] and info["api_version"] >= 570 - 100 and "instance" in info
    assert client.whoami() == "admin"


def test_bad_token_gives_auth_error(inventree_server):
    url, _ = inventree_server
    with pytest.raises(AuthError):
        InvenTreeClient(url, "not-a-real-token").whoami()


def test_search_assemblies_finds_seeded(client):
    found = {p.pk: p for p in client.search_assemblies("PCBA")}
    assert {22, 23, 24} <= set(found)
    assert found[22].revision == "A" and found[22].assembly and found[22].ipn == "PCBA-DEMO"
    assert not any(not p.assembly for p in found.values())
    assert client.search_assemblies("zzz-no-such-thing") == []


def test_search_components_excludes_assemblies(client):
    found = client.search_components("10k")
    assert any(p.ipn == "RES-10K-0603" for p in found)
    assert all(p.component and p.active for p in found)
    inactive = client.search_components("10k", active_only=False)
    assert any(p.ipn == "RES-OBSOLETE-0805" and not p.active for p in inactive)


def test_resolve_mixture(client):
    out = client.resolve(
        [
            "RES-10K-0603",
            " res-1k-0603 ",
            "3",
            "NO-SUCH-PART",
            "999999",
            "PCBA-DEMO",
            "RES-OBSOLETE-0805",
            "PCBA-SENSOR",
        ]
    )
    assert out["RES-10K-0603"].pk == 1
    assert out["res-1k-0603"].pk == 2  # case-insensitive like the server, whitespace trimmed
    assert out["3"].ipn == "RES-100R-0603"  # primary key
    assert out["NO-SUCH-PART"] == ResolveFailure("not found")
    assert out["999999"] == ResolveFailure("not found")
    assert out["PCBA-DEMO"] == ResolveFailure("ambiguous IPN: 2 parts")  # rev A and rev B, both active
    assert out["RES-OBSOLETE-0805"].pk == 21 and not out["RES-OBSOLETE-0805"].active
    assert out["PCBA-SENSOR"].pk == 24


def test_get_part_not_found(client):
    with pytest.raises(NotFoundError):
        client.get_part(999999)


def test_seeded_demo_bom(client):
    items = client.get_bom(22)
    assert len(items) == 6 and not any(i.inherited_from_other for i in items)
    assert any(i.note == "Place close to the MCU supply pins" for i in items)
    assert all(isinstance(i.sub_part_detail, PartInfo) for i in items)
    assert client.get_bom(23) == []


def test_validation_error_from_server(client, scratch):
    with pytest.raises(ValidationError) as e:
        client.create_bom_item(
            scratch.pk, scratch.pk, 1, "X1"
        )  # recursive: the part cannot be its own sub part
    assert "sub_part" in e.value.fields
    with pytest.raises(ValidationError) as e:
        client.create_bom_item(scratch.pk, 1, 0, "R1")
    assert "Quantity" in str(e.value)


def test_inherited_lines_are_flagged(client, scratch):
    tpl_cat = client._request("GET", "/api/part/22/")["category"]

    def mk(**kw):
        return client._request(
            "POST",
            "/api/part/",
            json={
                "name": "scratch variant",
                "description": "t",
                "category": tpl_cat,
                "assembly": True,
                "component": False,
                **kw,
            },
        )

    tpl = mk(IPN=f"TEST-TPL-{uuid.uuid4().hex[:6]}", is_template=True, name="scratch template")
    var = mk(IPN=f"TEST-VAR-{uuid.uuid4().hex[:6]}", variant_of=tpl["pk"])
    try:
        client._request(
            "POST", "/api/bom/", json={"part": tpl["pk"], "sub_part": 1, "quantity": 1, "inherited": True}
        )
        own = client.create_bom_item(var["pk"], 2, 1, "C1")
        items = {i.sub_part: i for i in client.get_bom(var["pk"])}
        assert items[1].inherited_from_other and not items[2].inherited_from_other and own.pk == items[2].pk
        d = diff_bom(list(items.values()), [], var["pk"])
        assert [i.sub_part for i in d.inherited] == [1] and [e.sub_part for e in d.removed] == [2]
    finally:
        for pk in (var["pk"], tpl["pk"]):
            for i in client._request("GET", "/api/bom/", params={"part": pk}):
                client._request("DELETE", f"/api/bom/{i['pk']}/")
            client._request("PATCH", f"/api/part/{pk}/", json={"active": False})
            client._request("DELETE", f"/api/part/{pk}/")


def board_parts(extra=()):
    return [
        bp("R1", pn="RES-10K-0603"),
        bp("R2", pn="RES-10K-0603"),
        bp("R3", pn="RES-10K-0603"),
        bp("C1", "100n", "C_0402", pn="CAP-100N-0402"),
        bp("U1", "MCU", "LQFP-48", pn="IC-STM32G0"),
        *extra,
    ]


def lines_for(client, parts):
    keys = [p.fields["PN"] for p in parts if "PN" in p.fields]
    return build_lines(parts, "PN", client.resolve(keys))


def test_round_trip(client, scratch):
    # 1. first upload: only creates
    res = lines_for(client, board_parts())
    assert not res.unmatched and len(res.lines) == 3
    d = diff_bom(client.get_bom(scratch.pk), res.lines, scratch.pk)
    assert d.is_empty_server and len(d.added) == 3 and not d.changed
    rep = apply(client, scratch.pk, d, validate=True, bom_result=res)
    assert rep.ok and len(rep.created) == 3 and rep.validated

    # 2. re-diff is all unchanged
    server = client.get_bom(scratch.pk)
    d = diff_bom(server, res.lines, scratch.pk)
    assert d.counts["unchanged"] == 3 and not d.has_changes
    r_line = next(i for i in server if i.sub_part == 1)
    assert r_line.reference == "R1, R2, R3" and r_line.quantity == 3

    # 3. the user adds a note on the server to an unchanged line (and another to the line that will change)
    client.update_bom_item(r_line.pk, note="hand written note")
    c_line = next(i for i in server if i.sub_part == 6)
    client.update_bom_item(c_line.pk, note="decoupling")

    # 4. change the board: R4 added (qty 3 -> 4), C1 removed, a new part J1 added
    parts = board_parts([bp("R4", pn="RES-10K-0603"), bp("J1", "USB", "USB_C", pn="CON-USB-C")])
    parts = [p for p in parts if p.ref != "C1"]
    res2 = lines_for(client, parts)
    d = diff_bom(client.get_bom(scratch.pk), res2.lines, scratch.pk)
    assert [e.sub_part for e in d.added] == [14]  # CON-USB-C
    assert [(e.sub_part, e.changed_fields) for e in d.changed] == [(1, ("quantity", "reference"))]
    assert [e.sub_part for e in d.removed] == [6]  # CAP-100N-0402
    assert [e.sub_part for e in d.unchanged] == [11]

    # 5. apply; the changed line keeps its note
    rep = apply(client, scratch.pk, d, bom_result=res2)
    assert rep.ok and (len(rep.updated), len(rep.created), len(rep.deleted)) == (1, 1, 1)
    after = {i.sub_part: i for i in client.get_bom(scratch.pk)}
    assert set(after) == {1, 11, 14}
    assert after[1].note == "hand written note" and after[1].quantity == 4
    assert after[1].reference == "R1, R2, R3, R4"
    assert diff_bom(list(after.values()), res2.lines, scratch.pk).has_changes is False


def test_apply_reports_server_refusal_and_continues(client, scratch):
    res = lines_for(client, board_parts())
    d = diff_bom([], res.lines, scratch.pk)
    # make one line fail on the server: a quantity of zero is refused (board lines always have >= 1: tamper)
    d.added[0] = type(d.added[0])(**{**d.added[0].__dict__, "quantity": 0.0})
    rep = apply(client, scratch.pk, d)
    assert len(rep.failed) == 1 and "Quantity" in rep.failed[0].message and len(rep.created) == 2
    assert len(client.get_bom(scratch.pk)) == 2


def test_recursive_board_line_never_sent(client, scratch):
    res = build_lines([bp("X1", pn=scratch.ipn)], "PN", client.resolve([scratch.ipn]))
    d = diff_bom(client.get_bom(scratch.pk), res.lines, scratch.pk)
    assert len(d.errors) == 1 and not d.added
    assert apply(client, scratch.pk, d).steps == []


def test_validate_bom_response(client, scratch):
    client.create_bom_item(scratch.pk, 1, 1, "R1")
    status = client.validate_bom(scratch.pk)
    assert isinstance(status, dict)
