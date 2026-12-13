"""Compare the server's BOM of the target assembly with the board's lines (pure logic)."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

from .bom_model import compress_refs, plain_refs, ref_set
from .models import BomLine, PartInfo, ServerBomItem, natural_key

_QTY_EPS = 1e-9


class DiffKind(enum.Enum):
    """What would happen to one BOM line."""

    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"
    UNCHANGED = "unchanged"
    ERROR = "error"


@dataclass(frozen=True)
class DiffEntry:
    """One line of the comparison.

    ``board`` is the board line (None for REMOVED), ``server`` the server line (None for ADDED).
    ``quantity``/``reference`` are the values to write (the board's); ``changed_fields`` lists which of
    ``quantity``/``reference`` differ for CHANGED. ``message`` explains ERROR and special REMOVED entries.
    """

    kind: DiffKind
    sub_part: int | None
    part: PartInfo | None = None
    board: BomLine | None = None
    server: ServerBomItem | None = None
    quantity: float = 0.0
    reference: str = ""
    changed_fields: tuple[str, ...] = ()
    message: str = ""

    @property
    def reduces(self) -> bool:
        """True for a CHANGED line that lowers the server's quantity or drops designators it has."""
        if self.kind is not DiffKind.CHANGED or self.server is None or self.board is None:
            return False
        lowers = "quantity" in self.changed_fields and self.server.quantity > self.quantity + _QTY_EPS
        drops = bool(ref_set(self.server.reference) - ref_set(self.reference))  # what would be written
        return lowers or drops

    @property
    def label(self) -> str:
        """Readable name of the part on this line."""
        if self.part is not None:
            return self.part.label
        if self.server is not None and self.server.sub_part_detail is not None:
            return self.server.sub_part_detail.label
        return f"part {self.sub_part}"


@dataclass
class BomDiff:
    """Result of :func:`diff_bom`."""

    target_pk: int
    added: list[DiffEntry] = field(default_factory=list)
    removed: list[DiffEntry] = field(default_factory=list)
    changed: list[DiffEntry] = field(default_factory=list)
    unchanged: list[DiffEntry] = field(default_factory=list)
    errors: list[DiffEntry] = field(default_factory=list)
    inherited: list[ServerBomItem] = field(default_factory=list)
    server_line_count: int = 0
    # Only with ``keep_existing``: what was deliberately left alone (lines not removed, quantities and
    # designators not lowered), one readable sentence each, for the confirmation and the report.
    kept: list[str] = field(default_factory=list)

    @property
    def is_empty_server(self) -> bool:
        """True when the target has no BOM lines of its own (a first upload: only creates)."""
        return self.server_line_count == 0

    @property
    def has_changes(self) -> bool:
        """True when applying the diff would change anything on the server."""
        return bool(self.added or self.removed or self.changed)

    @property
    def at_risk(self) -> int:
        """Server lines the board-is-the-truth overwrite would delete or shrink."""
        return len(self.removed) + sum(1 for e in self.changed if e.reduces)

    def signature(self) -> tuple:
        """Return a hashable summary of every write this diff stands for (to notice a changed server)."""

        def key(e: DiffEntry) -> tuple:
            """One entry: what it does to which server line."""
            s = e.server
            return (
                e.kind.value,
                e.sub_part,
                s.pk if s else None,
                s.quantity if s else None,
                s.reference if s else None,
                e.quantity,
                e.reference,
                e.changed_fields,
            )

        return tuple(
            tuple(sorted((key(e) for e in group), key=repr))
            for group in (self.added, self.removed, self.changed, self.unchanged, self.errors)
        ) + (tuple(sorted((i.pk, i.sub_part, i.quantity, i.reference) for i in self.inherited)),)

    @property
    def counts(self) -> dict[str, int]:
        """Number of entries per kind (plus inherited lines, which are never touched)."""
        return {
            "added": len(self.added),
            "removed": len(self.removed),
            "changed": len(self.changed),
            "unchanged": len(self.unchanged),
            "errors": len(self.errors),
            "inherited": len(self.inherited),
        }


def diff_bom(
    server: list[ServerBomItem],
    board: list[BomLine],
    target_pk: int,
    *,
    compress: bool = False,
    keep_existing: bool = False,
) -> BomDiff:
    """Compare ``server`` lines with ``board`` lines for the assembly ``target_pk``.

    Lines match by sub part. A line is CHANGED when the quantity differs or the *set* of designators differs
    (``R1-R3`` equals ``R1, R2, R3``; the text is not compared, so an equivalent notation does not
    cause an update). Server lines inherited from a template are listed apart and never removed. When the
    server has several lines for one sub part the first is matched and the others are REMOVED with an
    explanation. A board line whose part is the target itself is an ERROR (an assembly cannot contain itself).
    Board lines without a part (unmatched) are ignored. ``compress`` selects the written reference notation.

    ``keep_existing`` is the add-and-update-only mode: server lines the board lacks are not removed, and a
    changed line never lowers the quantity or drops designators (it gets the larger quantity and the union
    of both designator sets). Whatever was kept is listed in ``BomDiff.kept``.
    """
    out = BomDiff(target_pk=target_pk)
    own: dict[int, list[ServerBomItem]] = {}
    for item in server:
        if item.inherited_from_other:
            out.inherited.append(item)
        else:
            own.setdefault(item.sub_part, []).append(item)
            out.server_line_count += 1

    seen_board: set[int] = set()
    for line in board:
        if line.part is None:
            continue
        pk = line.part.pk
        text = compress_refs(line.refs) if compress else plain_refs(line.refs)
        qty = float(line.quantity)
        if pk == target_pk:
            out.errors.append(
                DiffEntry(
                    DiffKind.ERROR,
                    pk,
                    line.part,
                    board=line,
                    message="the assembly cannot contain itself (recursive BOM)",
                )
            )
            continue
        if pk in seen_board:
            out.errors.append(
                DiffEntry(
                    DiffKind.ERROR,
                    pk,
                    line.part,
                    board=line,
                    message="the same part appears on two BOM lines",
                )
            )
            continue
        seen_board.add(pk)
        existing = own.pop(pk, [])
        if not existing:
            out.added.append(
                DiffEntry(DiffKind.ADDED, pk, line.part, board=line, quantity=qty, reference=text)
            )
            continue
        first, extra = existing[0], existing[1:]
        message = ""
        if keep_existing:
            # Never shrink: write the larger quantity and every designator either side knows.
            server_refs = ref_set(first.reference)
            lowers = first.quantity > qty + _QTY_EPS
            drops = bool(server_refs - frozenset(line.refs))
            if lowers or drops:
                message = (
                    f"kept the server's {first.quantity:g} x {first.reference or '(no references)'} "
                    f"(the board has {qty:g} x {plain_refs(line.refs)})"
                )
                out.kept.append(f"{line.part.label}: {message}")
            merged = sorted(server_refs | frozenset(line.refs), key=natural_key)
            qty = max(qty, first.quantity, float(len(merged)))  # a designator per piece at least
            text = compress_refs(merged) if compress else plain_refs(merged)
            new_set = frozenset(merged)
        else:
            new_set = frozenset(line.refs)
        changed = []
        if abs(first.quantity - qty) > _QTY_EPS:
            changed.append("quantity")
        if ref_set(first.reference) != new_set:
            changed.append("reference")
        kind = DiffKind.CHANGED if changed else DiffKind.UNCHANGED
        entry = DiffEntry(
            kind,
            pk,
            line.part,
            board=line,
            server=first,
            quantity=qty,
            reference=text,
            changed_fields=tuple(changed),
            message=message,
        )
        (out.changed if changed else out.unchanged).append(entry)
        for dup in extra:
            if keep_existing:
                out.kept.append(
                    f"{line.part.label}: duplicate server line {dup.reference or '(no references)'} kept"
                )
                continue
            out.removed.append(
                DiffEntry(
                    DiffKind.REMOVED,
                    pk,
                    line.part,
                    server=dup,
                    message="duplicate line for the same part on the server (the first is kept and updated)",
                )
            )

    # Whatever own server lines are left have no counterpart on the board.
    for pk, items in own.items():
        for item in items:
            if keep_existing:
                label = item.sub_part_detail.label if item.sub_part_detail else f"part {pk}"
                out.kept.append(
                    f"{label}: line {item.quantity:g} x {item.reference or '(no references)'} not removed "
                    "(not on the board)"
                )
                continue
            out.removed.append(
                DiffEntry(DiffKind.REMOVED, pk, item.sub_part_detail, server=item, message="not on the board")
            )
    return out
