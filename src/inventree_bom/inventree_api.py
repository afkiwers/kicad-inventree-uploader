"""Small InvenTree REST client: just what the BOM uploader needs (parts, BOM lines, validation).

Security notes: the API token is only ever put into the ``Authorization`` header of a request. It is never
part of a URL, an exception message, a ``repr`` or a log line (messages that come from the server or from
``requests`` are scrubbed of it as well).
"""

from __future__ import annotations

import ipaddress
import logging
import re
from typing import Any
from urllib.parse import urlsplit

import requests

from .models import PartInfo, ResolveFailure, ServerBomItem

log = logging.getLogger("inventree_bom")

# Oldest InvenTree API version we accept. A conservative floor, not a measured one: the client relies on
# part revisions, the BOM ``raw_amount``/``inherited`` fields, the ``IPN_regex`` part filter and the
# ``bom-validate`` endpoint, all of which exist in InvenTree 0.17 (autumn 2024, API ~280-300). Only API 570
# (InvenTree 1.7.3) has been exercised; raise the number if an older server turns out to misbehave.
MIN_API_VERSION = 300

# Keep IPN batch URLs well under the ~2 kB that proxies and servers tolerate.
_MAX_URL_CHARS = 1500
_MAX_KEYS_PER_BATCH = 40


class InvenTreeError(Exception):
    """Base of all errors raised by this module; ``str(e)`` is a short message fit for the user."""


class InvalidServerURL(InvenTreeError, ValueError):
    """The server address is not a usable http(s) URL."""


class UnsupportedServer(InvenTreeError):
    """The address answers, but it is not InvenTree or its API is too old."""


class AuthError(InvenTreeError):
    """The server rejected the token (HTTP 401) or the token lacks the rights (HTTP 403)."""


class NotFoundError(InvenTreeError):
    """The requested object does not exist (HTTP 404)."""


class ValidationError(InvenTreeError):
    """The server refused the data (HTTP 400); ``fields`` maps the field name to its messages."""

    def __init__(self, fields: dict[str, list[str]]) -> None:
        """Remember the field -> messages mapping and build the readable text."""
        self.fields = fields
        text = "; ".join(
            f"{name}: {' '.join(msgs)}" if name else " ".join(msgs) for name, msgs in fields.items()
        )
        super().__init__(text or "the server rejected the data")


class ConnectionFailed(InvenTreeError):
    """The server could not be reached (DNS, refused, timeout, TLS)."""


class ServerError(InvenTreeError):
    """The server failed (HTTP 5xx) or answered something unexpected."""


def normalize_base_url(url: str) -> str:
    """Validate a server address and return it without trailing slash (and without a trailing ``/api``).

    Only http and https are allowed; addresses carrying credentials (``user:pw@host``) are refused so a
    password can never end up in a settings file or a log.
    """
    text = (url or "").strip()
    try:
        parts = urlsplit(text)
        host, _ = parts.hostname, parts.port  # port access validates it
    except ValueError as e:
        raise InvalidServerURL("the server address is not a valid URL") from e
    if parts.scheme not in ("http", "https"):
        raise InvalidServerURL("the server address must start with http:// or https://")
    if not host:
        raise InvalidServerURL("the server address has no host name")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise InvalidServerURL(
            "the server address must not contain a user name or password (use the API token)"
        )
    path = parts.path.rstrip("/")
    if path.endswith("/api"):
        path = path[: -len("/api")]
    return f"{parts.scheme}://{parts.netloc}{path}"


def is_loopback_host(host: str) -> bool:
    """Return True for localhost, ``*.localhost`` and loopback IP addresses (127.0.0.0/8, ::1)."""
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _escape_regex(text: str) -> str:
    """Escape regex metacharacters portably (``re.escape`` also escapes ``-`` and spaces)."""
    return re.sub(r"([.^$*+?(){}\[\]|\\])", r"\\\1", text)


class InvenTreeClient:
    """Token-authenticated client for one InvenTree server."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        verify_tls: bool = True,
        timeout: float = 15.0,
        session: requests.Session | None = None,
    ) -> None:
        """Validate ``base_url`` and keep the token private to this object."""
        self.base_url = normalize_base_url(base_url)
        self._token = (token or "").strip()
        self.verify_tls = verify_tls
        self.timeout = timeout
        self._session = session or requests.Session()

    def __repr__(self) -> str:
        """Show the server only; the token is never included."""
        return f"InvenTreeClient({self.base_url!r})"

    @property
    def is_insecure(self) -> bool:
        """True when the token would travel unencrypted: ``http://`` to a host that is not loopback."""
        parts = urlsplit(self.base_url)
        return parts.scheme == "http" and not is_loopback_host(parts.hostname or "")

    # -- plumbing ---------------------------------------------------------------------------------------

    def _scrub(self, text: str) -> str:
        """Remove the token from ``text`` (defence in depth: it should never be there)."""
        return text.replace(self._token, "***") if self._token else text

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        retry: bool = False,
    ) -> Any:
        """Send one request and return the decoded JSON (None for 204); translate failures into our errors.

        ``retry`` allows one repeat after a connection error; only idempotent GETs pass it.
        """
        url = f"{self.base_url}{path}"
        headers = {"Authorization": f"Token {self._token}", "Accept": "application/json"}
        attempts = 2 if retry else 1
        for attempt in range(attempts):
            try:
                resp = self._session.request(
                    method,
                    url,
                    params=params,
                    json=json,
                    headers=headers,
                    timeout=self.timeout,
                    verify=self.verify_tls,
                )
                break
            except requests.exceptions.SSLError as e:
                raise ConnectionFailed(
                    "the TLS certificate of the server could not be verified: check the address, the "
                    "certificate, or (only for a server you trust) switch certificate checking off"
                ) from e
            except requests.exceptions.Timeout as e:
                if attempt + 1 < attempts:
                    continue
                raise ConnectionFailed(
                    f"the server did not answer within {self.timeout:g} s: check the address and your network"
                ) from e
            except requests.exceptions.RequestException as e:
                if attempt + 1 < attempts:
                    continue
                raise ConnectionFailed(
                    f"cannot connect to {urlsplit(self.base_url).netloc}: check the address (and port), "
                    "that the server is running and your network connection"
                ) from e
        log.debug("%s %s -> %s", method, path, resp.status_code)
        return self._handle(resp)

    def _handle(self, resp: requests.Response) -> Any:
        """Map a response to its JSON body or to the matching exception."""
        code = resp.status_code
        if 200 <= code < 300:
            if code == 204 or not resp.content:
                return None
            try:
                return resp.json()
            except ValueError as e:
                raise ServerError(
                    "the address answered, but not with InvenTree API data: is the URL right?"
                ) from e
        detail = self._detail(resp)
        if code == 400:
            raise ValidationError(self._field_errors(resp))
        if code == 401:
            raise AuthError(
                "the server did not accept the API token: check that it is correct and not expired"
            )
        if code == 403:
            raise AuthError(f"the API token is not allowed to do this ({detail or 'permission denied'})")
        if code == 404:
            raise NotFoundError(f"not found on the server{': ' + detail if detail else ''}")
        if code >= 500:
            raise ServerError(f"the server reported an internal error (HTTP {code})")
        raise InvenTreeError(
            f"unexpected answer from the server (HTTP {code}){': ' + detail if detail else ''}"
        )

    def _detail(self, resp: requests.Response) -> str:
        """Return the ``detail`` text of an error body, scrubbed and shortened ("" when there is none)."""
        try:
            body = resp.json()
        except ValueError:
            return ""
        if isinstance(body, dict) and isinstance(body.get("detail"), str):
            return self._scrub(body["detail"])[:200]
        return ""

    def _field_errors(self, resp: requests.Response) -> dict[str, list[str]]:
        """Parse a 400 body (``{field: [messages]}``, a list or a string) into field -> messages."""
        try:
            body = resp.json()
        except ValueError:
            return {"": ["the server rejected the data"]}

        def msgs(value: Any) -> list[str]:
            """Flatten a message / list / dict into strings."""
            if isinstance(value, (list, tuple)):
                return [m for v in value for m in msgs(v)]
            if isinstance(value, dict):
                return [f"{k}: {m}" for k, v in value.items() for m in msgs(v)]
            return [self._scrub(str(value))]

        if isinstance(body, dict):
            return {("" if k in ("non_field_errors", "detail") else k): msgs(v) for k, v in body.items()}
        return {"": msgs(body)}

    def _get_all(self, path: str, params: dict[str, Any], limit: int = 500) -> list[dict]:
        """GET a list endpoint with pagination (follows ``offset`` until ``count`` is reached)."""
        out: list[dict] = []
        offset = 0
        while True:
            data = self._request("GET", path, params={**params, "limit": limit, "offset": offset}, retry=True)
            rows = data["results"] if isinstance(data, dict) else data
            out.extend(rows)
            if not isinstance(data, dict) or not data.get("next") or not rows:
                return out
            offset += len(rows)

    # -- server -----------------------------------------------------------------------------------------

    def server_info(self) -> dict[str, Any]:
        """Return ``{"version", "api_version", "instance"}``; refuse non-InvenTree servers and old APIs."""
        data = self._request("GET", "/api/", retry=True)
        if not isinstance(data, dict) or "apiVersion" not in data or "version" not in data:
            raise UnsupportedServer("the address answers, but it does not look like an InvenTree server")
        api_version = int(data["apiVersion"])
        if api_version < MIN_API_VERSION:
            raise UnsupportedServer(
                f"InvenTree {data['version']} (API {api_version}) is too old: this plugin needs API "
                f"{MIN_API_VERSION} or newer (InvenTree 0.17+)"
            )
        return {
            "version": str(data["version"]),
            "api_version": api_version,
            "instance": data.get("instance") or "",
        }

    def whoami(self) -> str:
        """User name the token belongs to (also proves the token works)."""
        data = self._request("GET", "/api/user/me/", retry=True)
        return str(data.get("username", "")) if isinstance(data, dict) else ""

    # -- parts ------------------------------------------------------------------------------------------

    def _search_parts(self, text: str, limit: int, **flags: str) -> list[PartInfo]:
        """One paged ``/api/part/`` search with the given filter flags."""
        params = {"search": text.strip(), "limit": limit, **flags}
        data = self._request("GET", "/api/part/", params=params, retry=True)
        rows = data["results"] if isinstance(data, dict) else data
        return [PartInfo.from_api(r) for r in rows[:limit]]

    def search_assemblies(self, text: str, limit: int = 20) -> list[PartInfo]:
        """Active assembly parts matching ``text`` (name, description, IPN, ...), for the target picker."""
        return self._search_parts(text, limit, assembly="true", active="true")

    def search_components(self, text: str, limit: int = 20, *, active_only: bool = True) -> list[PartInfo]:
        """Component parts matching ``text``, for linking an unmatched board part by hand."""
        flags = {"component": "true"}
        if active_only:
            flags["active"] = "true"
        return self._search_parts(text, limit, **flags)

    def get_part(self, pk: int) -> PartInfo:
        """One part by primary key (``NotFoundError`` when it does not exist)."""
        return PartInfo.from_api(self._request("GET", f"/api/part/{int(pk)}/", retry=True))

    def resolve(self, keys: list[str]) -> dict[str, PartInfo | ResolveFailure]:
        """Look up the ID strings found on the board.

        An all-digit key is a primary key (when no such part exists it is tried as an IPN, for shops with
        numeric IPNs); anything else is an IPN, compared case-insensitively because the server does so.
        IPNs go out in batches (``IPN_regex``), pks one request each. An IPN used by several parts resolves
        only if exactly one of them is active (or exactly one matches the case exactly); otherwise it fails
        as ambiguous. Inactive parts are returned like any other: the model flags them.
        """
        result: dict[str, PartInfo | ResolveFailure] = {}
        ipn_keys: list[str] = []
        for raw in dict.fromkeys(k.strip() for k in keys):
            if not raw:
                continue
            if raw.isdigit() and len(raw) <= 9:
                try:
                    result[raw] = self.get_part(int(raw))
                    continue
                except NotFoundError:
                    pass  # maybe a numeric IPN
            ipn_keys.append(raw)
        by_ipn = self._fetch_by_ipn(ipn_keys)
        for key in ipn_keys:
            result[key] = self._pick(key, by_ipn.get(key.lower(), []))
        return result

    @staticmethod
    def _pick(key: str, candidates: list[PartInfo]) -> PartInfo | ResolveFailure:
        """Choose the one part for an IPN among the server's matches, or say why not."""
        if not candidates:
            return ResolveFailure("not found")
        if len(candidates) == 1:
            return candidates[0]
        exact = [p for p in candidates if p.ipn == key]
        if len(exact) == 1:
            return exact[0]
        pool = exact or candidates
        active = [p for p in pool if p.active]
        if len(active) == 1:
            return active[0]
        return ResolveFailure(f"ambiguous IPN: {len(pool)} parts", tuple(pool))

    def _fetch_by_ipn(self, ipns: list[str]) -> dict[str, list[PartInfo]]:
        """Fetch parts per lower-cased IPN in short-URL batches (one request per IPN as fallback)."""
        found: dict[str, list[PartInfo]] = {}
        batch: list[str] = []
        size = 0

        def flush() -> None:
            """Query the pending batch."""
            nonlocal batch, size
            if batch:
                self._query_ipns(batch, found)
            batch, size = [], 0

        for ipn in ipns:
            cost = len(_escape_regex(ipn)) * 3 + 4  # percent-encoding can triple the length
            if batch and (size + cost > _MAX_URL_CHARS or len(batch) >= _MAX_KEYS_PER_BATCH):
                flush()
            batch.append(ipn)
            size += cost
        flush()
        return found

    def _query_ipns(self, ipns: list[str], found: dict[str, list[PartInfo]]) -> None:
        """Fetch one batch with ``IPN_regex``; if the server refuses it, ask for each IPN separately."""
        try:
            pattern = "^(" + "|".join(_escape_regex(i) for i in ipns) + ")$"
            rows = self._get_all("/api/part/", {"IPN_regex": pattern})
        except (ServerError, ValidationError):
            rows = []
            for ipn in ipns:
                rows.extend(self._get_all("/api/part/", {"IPN": ipn}))
        wanted = {i.lower() for i in ipns}
        for row in rows:
            part = PartInfo.from_api(row)
            if part.ipn.lower() in wanted:  # the filters are lenient; never accept a stray row
                found.setdefault(part.ipn.lower(), []).append(part)

    # -- BOM --------------------------------------------------------------------------------------------

    @staticmethod
    def _bom_item(row: dict[str, Any], owner_pk: int | None = None) -> ServerBomItem:
        """Convert one ``/api/bom/`` row; ``owner_pk`` is the part whose BOM was asked for."""
        detail = row.get("sub_part_detail")
        owner = row.get("part")
        return ServerBomItem(
            pk=int(row["pk"]),
            sub_part=int(row["sub_part"]),
            quantity=float(row.get("quantity") or 0),
            reference=row.get("reference") or "",
            note=row.get("note") or "",
            inherited_from_other=owner_pk is not None and owner != owner_pk,
            sub_part_detail=PartInfo.from_api(detail) if isinstance(detail, dict) else None,
        )

    def get_bom(self, part_pk: int) -> list[ServerBomItem]:
        """Return the BOM lines of a part.

        The server also lists lines inherited from template parts; those carry
        ``inherited_from_other=True`` (their ``part`` is another part) and must not be changed here.
        """
        rows = self._get_all("/api/bom/", {"part": int(part_pk), "sub_part_detail": "true"})
        return [self._bom_item(r, int(part_pk)) for r in rows]

    @staticmethod
    def _number(value: float) -> int | float:
        """Whole numbers go out as ints (``4`` not ``4.0``)."""
        return int(value) if float(value).is_integer() else value

    def create_bom_item(
        self, part: int, sub_part: int, quantity: float, reference: str, note: str = ""
    ) -> ServerBomItem:
        """Add one BOM line (never retried: a repeated POST would create a duplicate)."""
        payload = {
            "part": int(part),
            "sub_part": int(sub_part),
            "quantity": self._number(quantity),
            "reference": reference,
            "note": note,
        }
        return self._bom_item(self._request("POST", "/api/bom/", json=payload), int(part))

    def update_bom_item(self, pk: int, **fields: Any) -> ServerBomItem:
        """PATCH the given fields of a BOM line (others, such as the note, stay untouched)."""
        if "quantity" in fields:
            fields["quantity"] = self._number(fields["quantity"])
        return self._bom_item(self._request("PATCH", f"/api/bom/{int(pk)}/", json=fields))

    def delete_bom_item(self, pk: int) -> None:
        """Delete one BOM line."""
        self._request("DELETE", f"/api/bom/{int(pk)}/")

    def validate_bom(self, part_pk: int) -> dict[str, Any]:
        """Mark the part's BOM as validated.

        InvenTree does the work in a background task when a worker
        runs; the returned dict is the server's task status (``complete``/``pending``).
        """
        data = self._request("PUT", f"/api/part/{int(part_pk)}/bom-validate/", json={"valid": True})
        return data if isinstance(data, dict) else {}
