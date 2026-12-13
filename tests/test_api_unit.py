import json
import logging

import pytest
import requests

from inventree_bom.inventree_api import (
    MIN_API_VERSION,
    AuthError,
    ConnectionFailed,
    InvalidServerURL,
    InvenTreeClient,
    InvenTreeError,
    NotFoundError,
    ServerError,
    UnsupportedServer,
    ValidationError,
    normalize_base_url,
)
from inventree_bom.models import PartInfo, ResolveFailure

TOKEN = "inv-secret-TOKEN-1234567890"


class FakeResponse:
    def __init__(self, status=200, body=None, text=None):
        self.status_code = status
        self._body = body
        self.content = b"x" if (body is not None or text) else b""
        self._text = text

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    """Scripted session: ``handler(method, url, params, json, headers)`` returns a response or raises."""

    def __init__(self, handler):
        self.handler = handler
        self.requests = []
        self.auth = []
        self.redirects = []

    def request(
        self,
        method,
        url,
        params=None,
        json=None,
        headers=None,
        timeout=None,
        verify=None,
        auth=None,
        allow_redirects=True,
    ):
        self.requests.append((method, url, params, json, headers, timeout, verify))
        self.auth.append(auth)
        self.redirects.append(allow_redirects)
        return self.handler(method, url, params, json, headers)


def client(handler, **kw):
    s = FakeSession(handler)
    return InvenTreeClient("http://127.0.0.1:8090/", TOKEN, session=s, **kw), s


def row(pk, ipn, *, active=True, revision=""):
    return {
        "pk": pk,
        "name": f"n{pk}",
        "IPN": ipn,
        "revision": revision,
        "active": active,
        "component": True,
        "assembly": False,
        "full_name": f"{ipn}",
    }


# -- URL handling --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, expected",
    [
        ("http://127.0.0.1:8090/", "http://127.0.0.1:8090"),
        ("  https://inv.example.com  ", "https://inv.example.com"),
        ("https://example.com/inventree/", "https://example.com/inventree"),
        ("https://example.com/api/", "https://example.com"),
        ("http://[::1]:8000", "http://[::1]:8000"),
    ],
)
def test_normalize_ok(url, expected):
    assert normalize_base_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "",
        "inv.example.com",
        "ftp://x.com",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://user:pw@inv.example.com",
        "https://user@inv.example.com",
        "https://",
        "http://host:notaport",
        "//x.com",
    ],
)
def test_normalize_rejects(url):
    with pytest.raises(InvalidServerURL):
        normalize_base_url(url)


def test_credentials_error_does_not_echo_the_password():
    with pytest.raises(InvalidServerURL) as e:
        normalize_base_url("https://alice:hunter2@x.com")
    assert "hunter2" not in str(e.value)


@pytest.mark.parametrize(
    "url, insecure",
    [
        ("http://127.0.0.1:8090", False),
        ("http://localhost:8090", False),
        ("http://[::1]:8090", False),
        ("http://127.5.5.5", False),
        ("http://inv.localhost", False),
        ("http://192.168.1.5", True),
        ("http://inventree.example.com", True),
        ("https://inventree.example.com", False),
        ("https://192.168.1.5", False),
    ],
)
def test_is_insecure(url, insecure):
    assert InvenTreeClient(url, TOKEN).is_insecure is insecure


def test_repr_hides_token():
    c = InvenTreeClient("http://127.0.0.1:8090", TOKEN)
    assert TOKEN not in repr(c) and TOKEN not in str(c.__dict__.get("base_url"))


# -- errors never contain the token -------------------------------------------------------------------


def _raise(exc):
    def h(*a):
        raise exc

    return h


@pytest.mark.parametrize(
    "handler, etype",
    [
        (lambda *a: FakeResponse(401, {"detail": f"Invalid token {TOKEN}"}), AuthError),
        (lambda *a: FakeResponse(403, {"detail": f"nope {TOKEN}"}), AuthError),
        (lambda *a: FakeResponse(404, {"detail": f"missing {TOKEN}"}), NotFoundError),
        (lambda *a: FakeResponse(400, {"quantity": [f"bad {TOKEN}"]}), ValidationError),
        (lambda *a: FakeResponse(500, {"detail": f"{TOKEN}"}), ServerError),
        (lambda *a: FakeResponse(418, {"detail": f"{TOKEN}"}), InvenTreeError),
        (_raise(requests.exceptions.ConnectionError(f"Max retries ... {TOKEN}")), ConnectionFailed),
        (_raise(requests.exceptions.ConnectTimeout(f"timeout {TOKEN}")), ConnectionFailed),
        (_raise(requests.exceptions.SSLError(f"cert {TOKEN}")), ConnectionFailed),
    ],
)
def test_token_never_in_error_text(handler, etype):
    c, _ = client(handler)
    with pytest.raises(etype) as e:
        c._request("GET", "/api/part/")
    err = e.value
    assert TOKEN not in str(err) and TOKEN not in repr(err) and TOKEN not in repr(err.args)
    assert str(err)  # a human message exists


def test_validation_error_formats_fields():
    c, _ = client(
        lambda *a: FakeResponse(
            400, {"sub_part": ["Invalid pk"], "non_field_errors": ["Oops"], "quantity": ["a", "b"]}
        )
    )
    with pytest.raises(ValidationError) as e:
        c.create_bom_item(1, 2, 1, "R1")
    assert e.value.fields == {"sub_part": ["Invalid pk"], "": ["Oops"], "quantity": ["a", "b"]}
    assert str(e.value) == "sub_part: Invalid pk; Oops; quantity: a b"


def test_auth_error_messages_are_distinct_and_human():
    c, _ = client(lambda *a: FakeResponse(401, {"detail": "Invalid token."}))
    with pytest.raises(AuthError, match="API token"):
        c.whoami()
    c, _ = client(lambda *a: FakeResponse(403, {"detail": "You do not have permission"}))
    with pytest.raises(AuthError, match="not allowed"):
        c.delete_bom_item(1)


def test_non_json_success_is_a_clear_error():
    c, _ = client(lambda *a: FakeResponse(200, None, text="<html>"))
    with pytest.raises(ServerError, match="not with InvenTree API data"):
        c.whoami()


def test_token_only_in_authorization_header_never_logged(caplog):
    c, s = client(lambda *a: FakeResponse(200, {"username": "admin"}))
    with caplog.at_level(logging.DEBUG, logger="inventree_bom"):
        assert c.whoami() == "admin"
    method, url, params, js, headers, timeout, verify = s.requests[0]
    # The token travels in the auth hook (which ~/.netrc cannot override), not in a plain header.
    prepared = requests.Request("GET", url).prepare()
    s.auth[0](prepared)
    assert prepared.headers["Authorization"] == f"Token {TOKEN}"
    assert "Authorization" not in headers and TOKEN not in url and not params
    assert TOKEN not in repr(s.auth[0])
    assert TOKEN not in caplog.text and caplog.text  # something was logged, without the token


def test_tls_and_timeout_options_forwarded():
    c, s = client(lambda *a: FakeResponse(200, {"username": "u"}), verify_tls=False, timeout=3.5)
    c.whoami()
    assert s.requests[0][5] == 3.5 and s.requests[0][6] is False


# -- retries ------------------------------------------------------------------------------------------


def test_get_retries_once_on_connection_error_post_never():
    calls = []

    def flaky(method, *a):
        calls.append(method)
        if len(calls) == 1:
            raise requests.exceptions.ConnectionError("x")
        return FakeResponse(200, {"username": "admin"})

    c, _ = client(flaky)
    assert c.whoami() == "admin" and calls == ["GET", "GET"]

    calls.clear()

    def always(method, *a):
        calls.append(method)
        raise requests.exceptions.ConnectionError("x")

    c, _ = client(always)
    with pytest.raises(ConnectionFailed):
        c.create_bom_item(1, 2, 1, "R1")
    assert calls == ["POST"]
    calls.clear()
    with pytest.raises(ConnectionFailed):
        c.whoami()
    assert calls == ["GET", "GET"]  # one retry only


# -- server_info ---------------------------------------------------------------------------------------


def test_server_info_ok_old_and_foreign():
    c, _ = client(lambda *a: FakeResponse(200, {"version": "1.7.3", "apiVersion": 570, "instance": "Home"}))
    assert c.server_info() == {"version": "1.7.3", "api_version": 570, "instance": "Home"}
    c, _ = client(lambda *a: FakeResponse(200, {"version": "0.9.0", "apiVersion": MIN_API_VERSION - 1}))
    with pytest.raises(UnsupportedServer, match="too old"):
        c.server_info()
    c, _ = client(lambda *a: FakeResponse(200, {"hello": "world"}))
    with pytest.raises(UnsupportedServer, match="does not look like"):
        c.server_info()


# -- searching ------------------------------------------------------------------------------------------


def test_search_assemblies_and_components_params():
    c, s = client(lambda *a: FakeResponse(200, {"count": 1, "results": [row(22, "PCBA")]}))
    res = c.search_assemblies("PCBA", limit=5)
    assert isinstance(res[0], PartInfo) and res[0].pk == 22
    assert s.requests[0][2] == {"search": "PCBA", "limit": 5, "assembly": "true", "active": "true"}
    c.search_components("10k")
    assert s.requests[1][2]["component"] == "true" and s.requests[1][2]["active"] == "true"
    c.search_components("10k", active_only=False)
    assert "active" not in s.requests[2][2]


# -- resolve -------------------------------------------------------------------------------------------


def make_server(parts):
    """A handler imitating the part list: IPN_regex / IPN / pk detail lookups over ``parts``."""
    import re

    def h(method, url, params, js, headers):
        if url.endswith("/api/part/"):
            params = params or {}
            rows = parts
            if "IPN_regex" in params:
                rx = re.compile(params["IPN_regex"], re.I)
                rows = [r for r in parts if rx.search(r["IPN"])]
            elif "IPN" in params:
                rows = [r for r in parts if r["IPN"].lower() == params["IPN"].lower()]
            return FakeResponse(200, {"count": len(rows), "next": None, "results": rows})
        pk = int(url.rstrip("/").rsplit("/", 1)[1])
        for r in parts:
            if r["pk"] == pk:
                return FakeResponse(200, r)
        return FakeResponse(404, {"detail": "No Part matches the given query."})

    return h


PARTS = [
    row(1, "RES-10K"),
    row(2, "CAP-100N"),
    row(3, "OLD", active=False),
    row(22, "PCBA-DEMO", revision="A"),
    row(23, "PCBA-DEMO", revision="B"),
    row(30, "DUP"),
    row(31, "DUP", active=False),
    row(40, "Mixed"),
    row(41, "MIXED"),
    row(50, "12345"),
    row(51, "A.B"),
    row(52, "AxB"),
]


def test_resolve_mixed():
    c, s = client(make_server(PARTS))
    keys = [
        "RES-10K",
        " res-10k ",
        "2",
        "99999",
        "nope",
        "PCBA-DEMO",
        "OLD",
        "DUP",
        "12345",
        "A.B",
        "",
        "Mixed",
    ]
    out = c.resolve(keys)
    assert out["RES-10K"].pk == 1 and out["res-10k"].pk == 1  # case-insensitive, whitespace trimmed
    assert out["2"].pk == 2  # a pk
    assert out["99999"] == ResolveFailure("not found")
    assert out["nope"] == ResolveFailure("not found")
    assert out["PCBA-DEMO"] == ResolveFailure("ambiguous IPN: 2 parts")
    assert len(out["PCBA-DEMO"].candidates) == 2  # the window names them
    assert out["OLD"].pk == 3 and not out["OLD"].active  # inactive is still returned
    assert out["DUP"].pk == 30  # exactly one active
    assert out["12345"].pk == 50  # numeric key: no pk 12345, falls back to the IPN
    assert out["A.B"].pk == 51  # regex metacharacter taken literally (AxB is not matched)
    assert out["Mixed"].pk == 40  # exact-case match wins over the case-variant
    assert "" not in out and len(out) == 11


def test_resolve_batches_ipns_into_few_requests():
    parts = [row(i, f"IPN-{i}") for i in range(1, 101)]
    c, s = client(make_server(parts))
    out = c.resolve([f"IPN-{i}" for i in range(1, 101)])
    assert all(isinstance(v, PartInfo) for v in out.values())
    list_calls = [r for r in s.requests if r[1].endswith("/api/part/")]
    assert 1 <= len(list_calls) <= 5  # not one per key


def test_resolve_falls_back_when_server_rejects_regex():
    base = make_server(PARTS)

    def h(method, url, params, js, headers):
        if params and "IPN_regex" in params:
            return FakeResponse(500, {"error": "DataError"})
        return base(method, url, params, js, headers)

    c, s = client(h)
    out = c.resolve(["RES-10K", "CAP-100N"])
    assert out["RES-10K"].pk == 1 and out["CAP-100N"].pk == 2
    assert sum(1 for r in s.requests if r[2] and "IPN" in r[2]) == 2


def test_resolve_ignores_stray_rows():
    def h(*a):
        return FakeResponse(200, {"results": [row(1, "OTHER")], "next": None})

    c, _ = client(h)
    assert c.resolve(["WANTED"])["WANTED"] == ResolveFailure("not found")


def test_resolve_follows_pagination():
    pages = {0: {"results": [row(1, "A")], "next": "x"}, 1: {"results": [row(2, "B")], "next": None}}
    c, _ = client(lambda m, u, p, j, h: FakeResponse(200, pages[p["offset"]]))
    out = c.resolve(["A", "B"])
    assert out["A"].pk == 1 and out["B"].pk == 2


# -- BOM ------------------------------------------------------------------------------------------------


def test_get_bom_flags_inherited_by_owner():
    rows = [
        {
            "pk": 1,
            "part": 100,
            "sub_part": 5,
            "quantity": 2.0,
            "reference": "R1",
            "note": "n",
            "inherited": False,
            "sub_part_detail": row(5, "X"),
        },
        {"pk": 2, "part": 99, "sub_part": 6, "quantity": 1.0, "reference": "", "note": "", "inherited": True},
    ]
    c, s = client(lambda *a: FakeResponse(200, rows))
    items = c.get_bom(100)
    assert [(i.pk, i.inherited_from_other) for i in items] == [(1, False), (2, True)]
    assert items[0].sub_part_detail.ipn == "X" and items[0].note == "n"


def test_create_update_delete_payloads():
    c, s = client(
        lambda m, *a: (
            FakeResponse(204)
            if m == "DELETE"
            else FakeResponse(
                201 if m == "POST" else 200,
                {"pk": 9, "part": 1, "sub_part": 2, "quantity": 4.0, "reference": "R1"},
            )
        )
    )
    item = c.create_bom_item(1, 2, 4.0, "R1, R2", note="hi")
    assert item.pk == 9
    assert s.requests[0][:2] == ("POST", "http://127.0.0.1:8090/api/bom/")
    assert s.requests[0][3] == {"part": 1, "sub_part": 2, "quantity": 4, "reference": "R1, R2", "note": "hi"}
    c.update_bom_item(9, quantity=2.5)
    assert s.requests[1][0] == "PATCH" and s.requests[1][3] == {"quantity": 2.5}
    c.delete_bom_item(9)
    assert s.requests[2][:2] == ("DELETE", "http://127.0.0.1:8090/api/bom/9/")
    c, s = client(lambda *a: FakeResponse(200, {"complete": True}))
    assert c.validate_bom(1) == {"complete": True}
    assert s.requests[0][0] == "PUT" and s.requests[0][3] == {"valid": True}
    assert json.dumps(s.requests[0][3])
