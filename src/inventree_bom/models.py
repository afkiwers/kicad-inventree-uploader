"""Plain data classes shared by the BOM modules (no I/O, no wx, no kipy)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


def natural_key(text: str) -> list[Any]:
    """Sort key that orders ``R2`` before ``R10`` (digit runs compare as numbers, case-insensitively)."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in re.split(r"(\d+)", text) if p]


@dataclass(frozen=True)
class PartInfo:
    """An InvenTree part as far as the uploader cares about it."""

    pk: int
    name: str
    ipn: str
    revision: str
    description: str
    active: bool
    assembly: bool
    component: bool
    thumbnail: str | None
    full_name: str
    locked: bool = False  # a locked assembly's BOM cannot be edited (the part's ``locked`` flag)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> PartInfo:
        """Build a PartInfo from one ``/api/part/`` JSON object (missing keys: defaults)."""
        return cls(
            pk=int(data["pk"]),
            name=data.get("name") or "",
            ipn=data.get("IPN") or "",
            revision=data.get("revision") or "",
            description=data.get("description") or "",
            active=bool(data.get("active", True)),
            assembly=bool(data.get("assembly", False)),
            component=bool(data.get("component", False)),
            thumbnail=data.get("thumbnail") or None,
            full_name=data.get("full_name") or data.get("name") or "",
            locked=bool(data.get("locked", False)),
        )

    @property
    def blocked_reason(self) -> str:
        """Why this part cannot receive a BOM ("locked", "inactive", "not an assembly"); "" when it can."""
        if self.locked:
            return "locked"
        if not self.active:
            return "inactive"
        if not self.assembly:
            return "not an assembly"
        return ""

    @property
    def label(self) -> str:
        """Short human label, e.g. ``RES-10K-0603 · Resistor 10k 0603 · Rev A`` (empty pieces left out)."""
        pieces = [self.ipn, self.name]
        if self.revision:
            pieces.append(f"Rev {self.revision}")
        return " · ".join(p for p in pieces if p) or f"part {self.pk}"


@dataclass(frozen=True)
class ResolveFailure:
    """Why an ID string could not be turned into exactly one part ("not found", "ambiguous IPN: 2 parts")."""

    reason: str
    # The parts an ambiguous ID could mean (not part of equality: only informative).
    candidates: tuple[PartInfo, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class ServerBomItem:
    """One BOM line as the server holds it.

    ``inherited_from_other`` is true when the line belongs to a template/ancestor of the requested part
    (the server lists those too): it can be seen but never edited or deleted through the part.
    """

    pk: int
    sub_part: int
    quantity: float
    reference: str
    note: str
    inherited_from_other: bool = False
    sub_part_detail: PartInfo | None = None


@dataclass(frozen=True)
class BoardPart:
    """One footprint of the open board with the data the BOM needs."""

    ref: str
    value: str
    footprint: str
    fields: dict[str, str] = field(default_factory=dict)
    dnp: bool = False
    exclude_from_bom: bool = False
    in_schematic: bool = True


@dataclass(frozen=True)
class BomLine:
    """Board parts that collapse into one BOM line (one InvenTree part, or one unresolved key).

    ``key`` is the raw ID string taken from the board field ("" when the field was missing); ``quantity`` is
    one per designator. ``linked_manually`` marks a line whose part the user picked by search.
    """

    part: PartInfo | None
    key: str
    refs: list[str]
    value: str = ""
    footprint: str = ""
    warnings: list[str] = field(default_factory=list)
    linked_manually: bool = False

    @property
    def quantity(self) -> int:
        """Number of board parts on the line."""
        return len(self.refs)

    @property
    def reference(self) -> str:
        """The designators as a plain, naturally sorted, comma separated string (``R1, R2, R3``)."""
        return ", ".join(sorted(self.refs, key=natural_key))


@dataclass(frozen=True)
class UnmatchedLine:
    """Board parts that could not be assigned to an InvenTree part, with the reason."""

    key: str
    reason: str
    refs: list[str]
    value: str = ""
    footprint: str = ""
    candidates: tuple[PartInfo, ...] = ()  # the parts an ambiguous ID could mean

    @property
    def group_id(self) -> str:
        """Return the ``manual_links`` key: the ID string, or ``value | footprint`` when there is none."""
        return self.key or f"{self.value} | {self.footprint}"

    @property
    def quantity(self) -> int:
        """Number of board parts on the line."""
        return len(self.refs)


@dataclass(frozen=True)
class SkippedPart:
    """A board part left out of the BOM and why (DNP, excluded from BOM, not in schematic, ...)."""

    ref: str
    reason: str
    value: str = ""
    footprint: str = ""
    key: str = ""  # the raw text of the part's InvenTree ID field ("" when it has none)
    part: PartInfo | None = None  # the InvenTree part that ID resolved to, when it did
    was: str = ""  # for an ignored part: what it would be otherwise ("unmatched, no InvenTree field", "DNP")

    @property
    def cause(self) -> str:
        """``"ignored"``, ``"dnp"``, ``"excluded"`` or ``"not_in_schematic"``, read from :attr:`reason`."""
        if self.reason.startswith("ignored"):
            return "ignored"
        if self.reason.startswith("DNP"):
            return "dnp"
        if self.reason.startswith("not in schematic"):
            return "not_in_schematic"
        return "excluded"


@dataclass(frozen=True)
class BomResult:
    """Outcome of :func:`inventree_bom.bom_model.build_lines`."""

    lines: list[BomLine] = field(default_factory=list)
    unmatched: list[UnmatchedLine] = field(default_factory=list)
    skipped: list[SkippedPart] = field(default_factory=list)
    # Parts the user put into this upload by hand although KiCad leaves them out (excluded, DNP, board-only):
    # they are grouped like any other part and are listed here, with the reason KiCad gives, for the report.
    forced: list[SkippedPart] = field(default_factory=list)
    # Parts the user chose to ignore (no InvenTree part, e.g. a jumper): neither unmatched nor skipped.
    ignored: list[SkippedPart] = field(default_factory=list)
    # Ignored designators that now resolve to an InvenTree part (uploaded; Stop ignoring is offered).
    stale_ignored: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Problems that make an upload meaningless (a designator on two footprints, an unannotated one): the
    # quantities would be wrong, so the UI blocks the upload until the board is fixed.
    errors: list[str] = field(default_factory=list)
