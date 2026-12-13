"""Regression tests for the independent review: transport safety, upload robustness, board checks, locks."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import requests

from helpers import bp, line, part, srv
from inventree_bom import instance
from inventree_bom import settings as st
from inventree_bom.bom_model import build_lines
from inventree_bom.diff import DiffKind, diff_bom
from inventree_bom.inventree_api import (
    AuthError,
    InvenTreeClient,
    InvenTreeError,
    ServerError,
    is_pk_text,
)
from inventree_bom.models import BoardPart, PartInfo, ResolveFailure
from inventree_bom.sync import (
    StaleBomError,
    TargetBlockedError,
    apply,
    recheck,
)
from inventree_bom.ui import viewmodel as vm

TARGET = 100
R, C, U, N = part(1, "RES"), part(2, "CAP"), part(3, "IC"), part(4, "NEW")


# -- a tiny HTTP server to test the real transport ------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    """Records what arrives; behaviour is set by the server's ``script`` dict."""

    def log_message(self, *args):  # noqa: D401 - silence the test server
        pass

    def _do(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.server.seen.append((self.command, self.path, self.headers.get("Authorization")))
        redirect = self.server.script.get((self.command, self.path))
        if redirect:
            self.send_response(301)
            self.send_header("Location", redirect)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(self.server.script.get("body", {"count": 0, "results": [], "next": None})).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PATCH = do_DELETE = _do


@pytest.fixture
def http_server(monkeypatch):
    """A local HTTP server; yields ``(base_url, server)`` with ``server.seen`` and ``server.script``."""
    # Never let a proxy from the developer's environment sit between the test and 127.0.0.1.
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    srv_ = HTTPServer(("127.0.0.1", 0), _Handler)
    srv_.seen, srv_.script = [], {}
    threading.Thread(target=srv_.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv_.server_port}", srv_
    srv_.shutdown()
    srv_.server_close()


# -- 1. redirects on writes, validated bodies, apply never loses the report ----------------------------


def test_redirected_post_is_an_error_not_a_get(http_server):
    url, server = http_server
    server.script[("POST", "/api/bom/")] = "/api/bom/?x=1"
    c = InvenTreeClient(url, "tok")
    with pytest.raises(InvenTreeError, match="redirected the request to /api/bom/"):
        c.create_bom_item(1, 2, 1, "R1")
    assert [(m, p) for m, p, _ in server.seen] == [("POST", "/api/bom/")]  # never repeated as a GET


def test_redirect_message_says_to_change_the_address(http_server):
    url, server = http_server
    server.script[("PATCH", "/api/bom/5/")] = "https://inventree.example.com/api/bom/5/"
    c = InvenTreeClient(url, "tok")
    with pytest.raises(InvenTreeError) as info:
        c.update_bom_item(5, quantity=2)
    assert "https://inventree.example.com" in str(info.value) and "Settings" in str(info.value)


def test_apply_over_a_redirecting_server_returns_a_report(http_server):
    url, server = http_server
    server.script[("POST", "/api/bom/")] = "/api/bom/?x=1"
    c = InvenTreeClient(url, "tok")
    rep = apply(c, 1, diff_bom([], [line(part(5, "I"), "R1")], 1))
    assert len(rep.failed) == 1 and "redirected" in rep.failed[0].message


@pytest.mark.parametrize("body", [{"count": 0, "results": []}, [], {"pk": 3}, "<html>", None])
def test_write_with_a_foreign_body_is_an_error(http_server, body):
    url, server = http_server
    server.script["body"] = body
    c = InvenTreeClient(url, "tok")
    with pytest.raises(ServerError, match="not a BOM line"):
        c.create_bom_item(1, 2, 1, "R1")
    with pytest.raises(ServerError, match="not a BOM line"):
        c.update_bom_item(1, quantity=2)


class Boom:
    """A writer whose every call raises something that is not an InvenTreeError."""

    def __init__(self, exc):
        self.exc = exc
        self.calls = 0

    def create_bom_item(self, part, sub_part, quantity, reference, note=""):
        self.calls += 1
        raise self.exc

    def update_bom_item(self, pk, **fields):
        self.calls += 1
        raise self.exc

    def delete_bom_item(self, pk):
        self.calls += 1
        raise self.exc

    def validate_bom(self, part_pk):
        raise self.exc


def test_unexpected_exception_is_recorded_per_step_and_the_run_continues():
    d = diff_bom([srv(10, 1, 1, "R1"), srv(12, 3, 1, "U1")], [line(R, "R1", "R2"), line(N, "X1")], TARGET)
    seen = []
    w = Boom(KeyError("pk"))
    rep = apply(w, TARGET, d, validate=True, progress=lambda *a: seen.append(a))
    assert w.calls == 3 and len(rep.failed) == 3 and not rep.ok  # update, create, delete all tried
    assert "KeyError" in rep.failed[0].message and "pk" in rep.failed[0].message
    assert len(seen) == 3 and rep.validated is None  # no validation after failures
    assert rep.to_markdown() and rep.to_csv()


def test_unexpected_exception_in_validation_is_reported():
    class V(Boom):
        def create_bom_item(self, *a, **k):
            return None

    rep = apply(V(ValueError("bad")), TARGET, diff_bom([], [line(R, "R1")], TARGET), validate=True)
    assert rep.validated is False and "ValueError" in rep.validate_message


def test_a_failing_progress_callback_does_not_stop_the_upload():
    class W(Boom):
        def create_bom_item(self, *a, **k):
            self.calls += 1

    def bad(*a):
        raise RuntimeError("gui gone")

    w = W(None)
    rep = apply(w, TARGET, diff_bom([], [line(R, "R1"), line(C, "C1")], TARGET), progress=bad)
    assert w.calls == 2 and rep.ok


# -- 2/3. keep existing lines, what the confirmation says ----------------------------------------------


def test_keep_existing_does_not_remove_or_reduce():
    server = [srv(10, 1, 6, "R1, R2, R3, R4, R5, R6"), srv(11, 2, 1, "C1"), srv(12, 3, 1, "U1")]
    board = [line(R, "R1", "R2", "R3", "R4", "R7"), line(C, "C1")]
    normal = diff_bom(server, board, TARGET)
    assert len(normal.removed) == 1 and normal.changed[0].reduces and normal.at_risk == 2
    keep = diff_bom(server, board, TARGET, keep_existing=True)
    assert not keep.removed and keep.at_risk == 0
    # the larger quantity and every designator either side knows: nothing is lowered, R7 is added
    entry = keep.changed[0]
    assert entry.quantity == 7 and set(entry.reference.split(", ")) == {f"R{i}" for i in range(1, 8)}
    assert len(keep.kept) == 2 and any("U1" in k or "line 1 x U1" in k for k in keep.kept)


def test_keep_existing_leaves_a_smaller_board_line_unchanged():
    keep = diff_bom(
        [srv(10, 1, 6, "R1, R2, R3, R4, R5, R6")], [line(R, "R1", "R2")], TARGET, keep_existing=True
    )
    assert keep.counts["unchanged"] == 1 and not keep.has_changes
    assert keep.unchanged[0].message.startswith("kept the server's 6")


def test_apply_reports_what_was_kept():
    d = diff_bom([srv(12, 3, 1, "U1")], [line(R, "R1")], TARGET, keep_existing=True)

    class W(Boom):
        def create_bom_item(self, *a, **k):
            return None

    rep = apply(W(None), TARGET, d)
    assert len(rep.kept) == 1 and "## Kept on the server" in rep.to_markdown()
    assert "kept" in rep.to_csv()


def test_confirm_lines_show_what_changes_for_a_reference_only_change():
    d = diff_bom([srv(10, 1, 2, "R1, R2")], [line(R, "R1", "R5")], TARGET)
    (text,) = vm.confirm_lines(d)
    assert "~ " in text and "qty" not in text  # the quantity did not change: not mentioned
    assert "refs +R5, −R2" in text


def test_confirm_lines_show_quantity_and_references():
    d = diff_bom([srv(10, 1, 2, "R1, R2")], [line(R, "R1", "R2", "R3")], TARGET)
    (text,) = vm.confirm_lines(d)
    assert "qty 2 → 3" in text and "refs +R3" in text


def test_confirm_warning_names_unmatched_parts_when_lines_would_go():
    r10 = part(1, "RES")
    res = build_lines(
        [bp("R1", pn="RES"), bp("X1", pn="NOPE")], "PN", {"RES": r10, "NOPE": ResolveFailure("not found")}
    )
    d = diff_bom([srv(10, 1, 1, "R1"), srv(11, 3, 1, "U1")], res.lines, TARGET)
    text, items = vm.confirm_warning(res, d)
    assert "1 board part is unmatched" in text and "1 server line will be removed or reduced" in text
    assert items and "X1" in items[0] and "not found" in items[0]
    # nothing at risk -> no warning
    d2 = diff_bom([srv(10, 1, 1, "R1")], res.lines, TARGET)
    assert vm.confirm_warning(res, d2) == ("", [])


def test_banner_mentions_the_risk_and_the_change_summary_counts_kept():
    r10 = part(1, "RES")
    res = build_lines([bp("R1", pn="RES"), bp("X1", pn="NOPE")], "PN", {"RES": r10})
    d = diff_bom([srv(10, 1, 1, "R1"), srv(11, 3, 1, "U1")], res.lines, TARGET)
    b = vm.banner_for(
        error=None, configured=True, loading="", target_label="A", diff=d, line_count=1, unmatched_parts=1
    )
    assert "1 board part is unmatched" in b.text and "keep existing lines" in b.text
    keep = diff_bom([srv(10, 1, 1, "R1"), srv(11, 3, 1, "U1")], res.lines, TARGET, keep_existing=True)
    assert "1 existing line kept" in vm.change_summary(keep, 1)


# -- 4. board checks that block the upload -------------------------------------------------------------


def test_duplicate_designator_blocks_the_upload():
    res = build_lines([bp("C2", pn="CAP"), bp("C2", pn="CAP"), bp("C3", pn="CAP")], "PN", {"CAP": C})
    assert res.errors == ["C2 is used by 2 footprints — fix the annotation in KiCad, then Refresh"]
    block = vm.blocking_problem(res, None, None)
    assert block is not None and block.board and block.action == "refresh" and "C2 is used by 2" in block.text
    b = vm.banner_for(
        error=None, configured=True, loading="", target_label="", diff=None, line_count=1, block=block
    )
    assert b.kind == "error" and "C2 is used by 2 footprints" in b.text
    st_ = vm.primary_button(
        busy=False,
        uploading=False,
        has_result=True,
        has_target=True,
        diff=None,
        has_error=False,
        blocked=block.text,
    )
    assert not st_.enabled and "C2" in st_.tooltip


@pytest.mark.parametrize("ref", ["R?", "?", ""])
def test_unannotated_designator_blocks(ref):
    res = build_lines([bp(ref, pn="RES"), bp("R1", pn="RES")], "PN", {"RES": R})
    assert len(res.errors) == 1 and "annotate" in res.errors[0]


def test_distinct_and_skipped_designators_do_not_block():
    # one footprint per designator (a multi-unit symbol is still ONE footprint); a DNP twin is skipped
    parts = [bp("U1A", pn="IC"), bp("U1B", pn="IC"), bp("R1", pn="RES"), bp("R1", pn="RES", dnp=True)]
    res = build_lines(parts, "PN", {"IC": U, "RES": R})
    assert res.errors == [] and res.warnings == []


def test_warnings_are_shown_in_the_banner_when_not_blocking():
    d = diff_bom([srv(10, 1, 1, "R1")], [line(R, "R1", "R2")], TARGET)
    b = vm.banner_for(
        error=None,
        configured=True,
        loading="",
        target_label="A",
        diff=d,
        line_count=1,
        warnings=("something odd",),
    )
    assert "⚠ something odd" in b.text


# -- 6. a stale diff is noticed before anything is written ---------------------------------------------


class Reader:
    """get_part / get_bom with a scripted BOM and part."""

    def __init__(self, bom, assembly=None):
        self.bom = bom
        self.assembly = assembly or part(TARGET, "ASM", assembly=True)

    def get_part(self, pk):
        return self.assembly

    def get_bom(self, pk):
        return self.bom


def test_recheck_passes_when_nothing_changed():
    server = [srv(10, 1, 1, "R1")]
    lines = [line(R, "R1", "R2")]
    confirmed = diff_bom(server, lines, TARGET)
    again = recheck(Reader(list(server)), TARGET, lines, confirmed)
    assert again.signature() == confirmed.signature()


def test_recheck_detects_a_changed_server_bom():
    lines = [line(R, "R1", "R2")]
    confirmed = diff_bom([srv(10, 1, 1, "R1")], lines, TARGET)
    moved = [srv(10, 1, 2, "R1, R2")]  # somebody already fixed it
    with pytest.raises(StaleBomError) as info:
        recheck(Reader(moved), TARGET, lines, confirmed)
    assert info.value.fresh_bom == moved
    with pytest.raises(StaleBomError):  # a line added by someone else
        recheck(Reader([srv(10, 1, 1, "R1"), srv(11, 2, 1, "C1")]), TARGET, lines, confirmed)


def test_recheck_detects_a_target_that_became_locked():
    lines = [line(R, "R1")]
    confirmed = diff_bom([], lines, TARGET)
    locked = PartInfo(TARGET, "A", "ASM", "", "", True, True, False, None, "A", locked=True)
    with pytest.raises(TargetBlockedError, match="locked"):
        recheck(Reader([], locked), TARGET, lines, confirmed)


def test_signature_ignores_notes_but_sees_quantities():
    a = diff_bom([srv(10, 1, 1, "R1", note="x")], [line(R, "R1", "R2")], TARGET)
    b = diff_bom([srv(10, 1, 1, "R1", note="other")], [line(R, "R1", "R2")], TARGET)
    c = diff_bom([srv(10, 1, 3, "R1")], [line(R, "R1", "R2")], TARGET)
    assert a.signature() == b.signature() != c.signature()


# -- 7. pk or IPN --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "is_pk"),
    [
        ("42", True),
        ("1", True),
        ("0603", False),
        ("0113", False),
        ("0", False),
        ("²", False),
        ("١٢٣", False),
        ("1234567890", False),
        ("12a", False),
        ("", False),
        ("4 2", False),
    ],
)
def test_is_pk_text(text, is_pk):
    assert is_pk_text(text) is is_pk


class _Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body
        self.content = b"x"
        self.headers = {}

    def json(self):
        return self._body


class _Session:
    """Answers /api/part/<pk>/ for pk 42 only and lists IPN matches."""

    def __init__(self):
        self.urls = []
        self.lock = threading.Lock()

    def request(self, method, url, params=None, **kw):
        with self.lock:
            self.urls.append(url.split("127.0.0.1:8090")[-1])
        if url.endswith("/api/part/42/"):
            return _Resp(200, {"pk": 42, "name": "n", "IPN": "P42", "active": True, "component": True})
        if "/api/part/" in url and url.rstrip("/").split("/")[-1].isdigit():
            return _Resp(404, {"detail": "Not found."})
        wanted = (params or {}).get("IPN_regex", "")
        rows = [
            {"pk": 7, "name": "r", "IPN": ipn, "active": True, "component": True}
            for ipn in ("0603", "0113", "²")
            if ipn in wanted
        ]
        return _Resp(200, {"results": rows, "next": None})


def test_leading_zero_and_unicode_digits_are_ipns_not_pks():
    s = _Session()
    c = InvenTreeClient("http://127.0.0.1:8090", "tok", session=s)
    out = c.resolve(["0603", "0113", "²", "42"])
    assert out["42"].pk == 42
    assert all(isinstance(out[k], PartInfo) and out[k].ipn == k for k in ("0603", "0113", "²"))
    pk_urls = [u for u in s.urls if u.rstrip("/").split("/")[-1].isdigit()]
    assert pk_urls == ["/api/part/42/"]  # "0603" was never asked as pk 603


def test_numeric_ipn_still_found_when_no_part_has_that_pk():
    s = _Session()
    c = InvenTreeClient("http://127.0.0.1:8090", "tok", session=s)
    out = c.resolve(["603"])  # a canonical number: tried as a pk first, then as an IPN
    assert isinstance(out["603"], ResolveFailure)
    assert any(u.endswith("/api/part/603/") for u in s.urls)


# -- 8. web URL ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "server",
    [
        "https://inv.example.com/api",
        "https://inv.example.com/api/",
        "https://inv.example.com/",
        "https://inv.example.com",
    ],
)
def test_part_web_url_never_contains_api(server):
    assert vm.part_web_url(server, 22) == "https://inv.example.com/web/part/22/"


def test_part_web_url_keeps_a_sub_path():
    assert vm.part_web_url("https://h/inventree/api", 5) == "https://h/inventree/web/part/5/"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://inv.example.com/api", "https://inv.example.com"),
        ("inv.example.com/API/", "https://inv.example.com"),
        ("https://h/sub/api/", "https://h/sub"),
        ("https://h/api/v2", "https://h/api/v2"),
    ],
)
def test_settings_normalise_strips_a_trailing_api(raw, expected):
    assert st.normalise_server_url(raw) == expected


# -- 9. locked assemblies and errors -------------------------------------------------------------------


def test_locked_flag_is_read_and_blocks():
    p = PartInfo.from_api(
        {"pk": 9, "name": "A", "IPN": "ASM", "assembly": True, "active": True, "locked": True}
    )
    assert p.locked and p.blocked_reason == "locked"
    assert PartInfo.from_api({"pk": 9, "assembly": True}).blocked_reason == ""
    assert PartInfo.from_api({"pk": 9, "assembly": True, "active": False}).blocked_reason == "inactive"
    assert PartInfo.from_api({"pk": 9, "assembly": False}).blocked_reason == "not an assembly"
    block = vm.blocking_problem(None, p, None)
    assert block is not None and "locked" in block.text and block.action == "change"
    b = vm.banner_for(
        error=None, configured=True, loading="", target_label="ASM", diff=None, line_count=1, block=block
    )
    assert b.kind == "error" and b.actions == ("change",)


def test_a_part_inside_its_own_bom_blocks():
    asm = part(TARGET, "ASM", assembly=True)
    res = build_lines([bp("R1", pn="ASM")], "PN", {"ASM": asm})
    d = diff_bom([], res.lines, TARGET)
    block = vm.blocking_problem(res, asm, d)
    assert block is not None and "cannot contain itself" in block.text
    assert d.errors[0].kind is DiffKind.ERROR


# -- 11. transport -------------------------------------------------------------------------------------


def test_netrc_cannot_replace_the_token(http_server, tmp_path, monkeypatch):
    url, server = http_server
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login someone password hunter2\n", encoding="utf-8")
    monkeypatch.setenv("NETRC", str(netrc))
    c = InvenTreeClient(url, "real-token")
    c.whoami()
    assert server.seen[-1][2] == "Token real-token"  # not "Basic ..." from ~/.netrc


def test_each_thread_gets_its_own_session():
    c = InvenTreeClient("http://127.0.0.1:8090", "tok")
    here = c._session
    assert c._session is here
    other = []
    t = threading.Thread(target=lambda: other.append(c._session))
    t.start()
    t.join()
    assert other[0] is not here and isinstance(here, requests.Session)


def test_resolve_of_many_pks_runs_in_parallel_and_keeps_every_answer():
    gate = threading.Barrier(2, timeout=5)  # two requests must be in flight at the same moment

    class S:
        def request(self, method, url, **kw):
            pk = int(url.rstrip("/").split("/")[-1])
            gate.wait() if pk in (1, 2) else None
            return _Resp(200, {"pk": pk, "name": f"n{pk}", "IPN": f"P{pk}", "active": True})

    c = InvenTreeClient("http://127.0.0.1:8090", "tok", session=S())
    out = c.resolve(["1", "2", "3", "4"])
    assert {k: v.pk for k, v in out.items()} == {"1": 1, "2": 2, "3": 3, "4": 4}


def test_resolve_pk_failure_other_than_not_found_propagates():
    class S:
        def request(self, method, url, **kw):
            return _Resp(401, {"detail": "no"}) if url.endswith("/2/") else _Resp(200, {"pk": 1, "IPN": "P"})

    c = InvenTreeClient("http://127.0.0.1:8090", "tok", session=S())
    with pytest.raises(AuthError):
        c.resolve(["1", "2", "3"])


# -- 12. one window per board --------------------------------------------------------------------------


@pytest.fixture
def cfgdir(tmp_path, monkeypatch):
    monkeypatch.setenv(st.CONFIG_DIR_ENV, str(tmp_path / "cfg"))
    return tmp_path / "cfg"


def _dead_pid():
    """PID of a process that has just ended."""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_second_window_for_the_same_board_is_refused(cfgdir):
    first = instance.acquire("C:/boards/a.kicad_pcb", pid=None)
    assert isinstance(first, instance.InstanceLock)
    again = instance.acquire("C:/boards/a.kicad_pcb")
    assert again == first.pid  # the holder's PID comes back
    first.release()
    assert isinstance(instance.acquire("C:/boards/a.kicad_pcb"), instance.InstanceLock)  # free again


def test_different_boards_do_not_block_each_other(cfgdir):
    a = instance.acquire("C:/boards/a.kicad_pcb")
    b = instance.acquire("C:/boards/b.kicad_pcb")
    assert isinstance(a, instance.InstanceLock) and isinstance(b, instance.InstanceLock)


def test_a_stale_lock_of_a_dead_process_is_taken_over(cfgdir):
    dead = _dead_pid()
    stale = instance.acquire("C:/boards/a.kicad_pcb", pid=dead)
    assert isinstance(stale, instance.InstanceLock) and stale.path.exists()
    assert not instance.pid_alive(dead)
    mine = instance.acquire("C:/boards/a.kicad_pcb")
    assert isinstance(mine, instance.InstanceLock)
    assert json.loads(mine.path.read_text(encoding="utf-8"))["pid"] == mine.pid


def test_a_corrupt_lock_file_counts_as_stale(cfgdir):
    path = instance.lock_path("x")
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")
    assert isinstance(instance.acquire("x"), instance.InstanceLock)


def test_release_only_removes_its_own_lock(cfgdir):
    lock = instance.acquire("x", pid=111111)
    other = instance.InstanceLock(lock.path, 222222)
    other.release()
    assert lock.path.exists()
    lock.release()
    assert not lock.path.exists()


def test_boardpart_dataclass_still_builds_from_dev_json():
    assert BoardPart(**{"ref": "R1", "value": "1k", "footprint": "R", "fields": {}}).ref == "R1"
