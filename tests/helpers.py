"""Builders shared by the unit tests."""

from __future__ import annotations

from inventree_bom.models import BoardPart, BomLine, PartInfo, ServerBomItem


def part(
    pk: int,
    ipn: str = "",
    *,
    name: str = "",
    active: bool = True,
    component: bool = True,
    assembly: bool = False,
    revision: str = "",
) -> PartInfo:
    """A PartInfo with sensible defaults."""
    return PartInfo(
        pk,
        name or f"part {pk}",
        ipn or f"IPN-{pk}",
        revision,
        "",
        active,
        assembly,
        component,
        None,
        f"IPN-{pk} | part {pk}",
    )


def bp(
    ref: str,
    value: str = "10k",
    footprint: str = "R_0603",
    *,
    pn: str | None = None,
    dnp: bool = False,
    exclude: bool = False,
    in_sch: bool = True,
    **fields: str,
) -> BoardPart:
    """A BoardPart; ``pn`` sets the ``PN`` field."""
    f = dict(fields)
    if pn is not None:
        f["PN"] = pn
    return BoardPart(ref, value, footprint, f, dnp, exclude, in_sch)


def line(p: PartInfo, *refs: str) -> BomLine:
    """A BomLine for ``p`` with the given designators."""
    return BomLine(p, p.ipn, list(refs))


def srv(
    pk: int, sub_part: int, qty: float, ref: str = "", note: str = "", inherited: bool = False
) -> ServerBomItem:
    """A ServerBomItem."""
    return ServerBomItem(pk, sub_part, qty, ref, note, inherited)
