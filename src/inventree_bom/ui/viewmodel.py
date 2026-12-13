"""View-model of the BOM window: everything that can be decided without wxPython.

The wx code only draws what this module computes: the table rows (:func:`build_rows`), filters and
sorting, the summary line, the status banner, the state of the primary button and the wording of the
confirmation.
"""

from __future__ import annotations

import csv
import dataclasses
import enum
import io
from collections.abc import Iterable
from dataclasses import dataclass, field

from ..bom_model import compress_refs, plain_refs, ref_set
from ..diff import BomDiff, DiffEntry, DiffKind
from ..inventree_api import AuthError, ConnectionFailed, InvalidServerURL, InvenTreeError, normalize_base_url
from ..models import BoardPart, BomLine, BomResult, PartInfo, SkippedPart, UnmatchedLine, natural_key
from ..sync import csv_safe

MINUS = "−"  # a real minus sign: lines up with the plus in "+5 added, -1 removed"


class RowKind(enum.Enum):
    """Where a table row comes from."""

    LINE = "line"  # a board line matched to an InvenTree part
    UNMATCHED = "unmatched"  # board parts without an InvenTree part
    REMOVED = "removed"  # a server line the board does not have
    UNCHECKED = "unchecked"  # board parts listed without any InvenTree lookup (server problem)
    SKIPPED = (
        "skipped"  # a board part left out of the BOM (DNP, excluded, board-only): only in the Skipped view
    )
    IGNORED = "ignored"  # a board part the user ignores (no part in InvenTree): only in the Skipped view


class RowStatus(enum.Enum):
    """Status of a table row; the value is the text shown in the first column."""

    READY = "✓ Ready"  # matched, but no assembly BOM to compare with yet
    SAME = "\u2713 Same"
    UNCHECKED = "? Not checked"
    SKIPPED = "○ Skipped"
    IGNORED = "○ Ignored"
    ADDED = "+ Added"
    CHANGED = "~ Changed"
    REMOVED = f"{MINUS} Removed"
    WARNING = "⚠ Warning"
    UNMATCHED = "✗ Unmatched"
    ERROR = "✗ Error"


# Order used when sorting by the status column: what needs attention first.
_STATUS_ORDER = [
    RowStatus.ERROR,
    RowStatus.UNMATCHED,
    RowStatus.WARNING,
    RowStatus.CHANGED,
    RowStatus.ADDED,
    RowStatus.REMOVED,
    RowStatus.READY,
    RowStatus.SAME,
    RowStatus.UNCHECKED,
    RowStatus.SKIPPED,
    RowStatus.IGNORED,
]

COLUMNS = ["Status", "IPN", "Name", "Qty", "References", "Value", "Footprint", "Note"]


class FilterMode(enum.Enum):
    """The toggles above the table."""

    ALL = "All"
    PROBLEMS = "Problems"
    CHANGES = "Changes"
    SKIPPED = "Skipped"


@dataclass(frozen=True)
class DisplayRow:
    """One table row, already formatted for display."""

    kind: RowKind
    status: RowStatus
    ipn: str
    name: str
    qty: str
    refs: str
    value: str
    footprint: str
    note: str
    details: tuple[str, ...] = ()
    group_id: str | None = None  # UnmatchedLine.group_id, for linking
    linked: bool = False  # the part was picked by hand for this upload
    has_warning: bool = False
    first_ref: str = ""
    qty_sort: float = 0.0
    part_pk: int | None = None  # the InvenTree part of a matched line
    include_refs: tuple[str, ...] = ()  # skipped board parts a right-click can put into this upload
    undo_refs: tuple[str, ...] = ()  # parts included by hand that a right-click can take out again
    ignore_refs: tuple[str, ...] = ()  # board parts without an InvenTree part that a right-click can ignore
    unignore_refs: tuple[str, ...] = ()  # ignored parts that a right-click can stop ignoring

    @property
    def status_text(self) -> str:
        """Status as shown: a warning sign is added to rows that carry warnings but have another status."""
        text = self.status.value
        if self.linked:
            text += " · linked"
        if self.undo_refs:
            text += " · +included"
        if self.has_warning and self.status not in (RowStatus.WARNING, RowStatus.ERROR, RowStatus.UNMATCHED):
            text += " ⚠"
        return text

    @property
    def is_problem(self) -> bool:
        """True for rows the "Problems" filter keeps."""
        return self.has_warning or self.status in (RowStatus.WARNING, RowStatus.UNMATCHED, RowStatus.ERROR)

    @property
    def is_skipped(self) -> bool:
        """True for rows the "Skipped" filter keeps: left-out board parts and the unmatched groups."""
        return self.kind in (RowKind.SKIPPED, RowKind.UNMATCHED, RowKind.IGNORED)

    @property
    def is_change(self) -> bool:
        """True for rows the "Changes" filter keeps."""
        return self.status in (RowStatus.ADDED, RowStatus.CHANGED, RowStatus.REMOVED)


def _qty_text(q: float) -> str:
    """``4`` for whole numbers, ``0.5`` otherwise."""
    return f"{q:g}"


def _refs_text(refs: Iterable[str], compress: bool) -> str:
    """Designators as shown in the table (compressed ``R1-R4`` when asked for)."""
    return compress_refs(refs) if compress else plain_refs(refs)


def _line_row(
    line: BomLine,
    entry: DiffEntry | None,
    compress: bool,
    forced: dict[str, SkippedPart] | None = None,
    stale_ignored: frozenset[str] = frozenset(),
) -> DisplayRow:
    """Row for a matched board line, coloured by its diff entry (None when no target is chosen yet).

    ``forced`` maps the designators the user included by hand to what KiCad says about them.
    """
    part = line.part
    assert part is not None
    inc = [r for r in line.refs if forced and r in forced]
    refs = _refs_text(line.refs, compress)
    qty = _qty_text(line.quantity)
    note = entry.server.note if entry is not None and entry.server is not None else ""
    details = [
        f"Part: {part.label} (InvenTree part {part.pk})",
        f"Board ID: {line.key}" if line.key else "Board ID: (picked by hand)",
        f"Designators ({line.quantity}): {', '.join(line.refs)}",
    ]
    if line.value or line.footprint:
        details.append(f"Board value / footprint: {line.value or '-'} / {line.footprint or '-'}")
    status = RowStatus.SAME
    if entry is None:
        status = RowStatus.WARNING if line.warnings else RowStatus.READY
    elif entry.kind is DiffKind.ERROR:
        status = RowStatus.ERROR
        details.append(f"Error: {entry.message}")
    elif entry.kind is DiffKind.ADDED:
        status = RowStatus.ADDED
        details.append("This line does not exist on the server yet and will be created.")
    elif entry.kind is DiffKind.CHANGED and entry.server is not None:
        status = RowStatus.CHANGED
        if "quantity" in entry.changed_fields:
            qty = f"{_qty_text(entry.server.quantity)} → {_qty_text(entry.quantity)}"
            details.append(f"Quantity: {_qty_text(entry.server.quantity)} → {_qty_text(entry.quantity)}")
        if "reference" in entry.changed_fields:
            details.append(f"References on the server: {entry.server.reference or '(none)'}")
            details.append(f"References on the board:  {refs}")
            details.append(f"Change: {ref_change_text(entry.server.reference, line.refs)}")
        if entry.message:
            details.append(f"Not reduced: {entry.message}.")
        details.append("Only the changed fields are written; the line's note and flags stay.")
    elif entry.kind is DiffKind.UNCHANGED:
        status = RowStatus.WARNING if line.warnings else RowStatus.SAME
        details.append(
            "Identical on the server." if not entry.message else f"Nothing is written: {entry.message}."
        )
    if note:
        details.append(f"Server note: {note}")
    for w in line.warnings:
        details.append(f"⚠ {w}")
    if line.linked_manually:
        details.append("The part was linked by hand for this upload (not written back to KiCad).")
    if inc:
        what = ", ".join(f"{r} ({_CAUSE_KICAD[forced[r].cause]})" for r in inc)  # type: ignore[index]
        details.append(
            f"Included manually for this upload: {what}. KiCad is not changed. Right-click the row and "
            "choose Don't include to take it out again."
        )
    if not note and line.warnings:
        note = "; ".join(line.warnings)
    if not note and inc:
        note = f"+ included manually: {', '.join(inc)}"
    return DisplayRow(
        kind=RowKind.LINE,
        status=status,
        ipn=part.ipn,
        name=part.name,
        qty=qty,
        refs=refs,
        value=line.value,
        footprint=line.footprint,
        note=note,
        details=tuple(details),
        linked=line.linked_manually,
        has_warning=bool(line.warnings),
        first_ref=line.refs[0] if line.refs else "",
        qty_sort=float(line.quantity),
        part_pk=part.pk,
        undo_refs=tuple(inc),
        unignore_refs=tuple(r for r in line.refs if r in stale_ignored),
    )


def _unmatched_row(u: UnmatchedLine, compress: bool) -> DisplayRow:
    """Row for board parts without an InvenTree part (skipped by the upload)."""
    return DisplayRow(
        kind=RowKind.UNMATCHED,
        status=RowStatus.UNMATCHED,
        ipn=u.key or "—",
        name="",
        qty=_qty_text(u.quantity),
        refs=_refs_text(u.refs, compress),
        value=u.value,
        footprint=u.footprint,
        note=u.reason,
        details=(
            f"Not uploaded: {u.reason}.",
            *(
                [
                    "Could be: "
                    + "; ".join(
                        f"{c.ipn} Rev {c.revision} (pk {c.pk})" if c.revision else f"{c.ipn} (pk {c.pk})"
                        for c in u.candidates
                    )
                ]
                if u.candidates
                else []
            ),
            f"Board ID: {u.key or '(none)'}",
            f"Designators ({u.quantity}): {', '.join(u.refs)}",
            f"Board value / footprint: {u.value or '-'} / {u.footprint or '-'}",
        ),
        group_id=u.group_id,
        first_ref=u.refs[0] if u.refs else "",
        qty_sort=float(u.quantity),
        ignore_refs=tuple(u.refs),
    )


# The same causes as KiCad words them (report, confirmation, details).
_CAUSE_KICAD = {
    "dnp": "marked DNP in KiCad",
    "excluded": "excluded from BOM in KiCad",
    "not_in_schematic": "not in the schematic in KiCad",
}

_CAUSE_PHRASE = {
    "dnp": "DNP",
    "excluded": "excluded from BOM",
    "not_in_schematic": "not in the schematic",
}

# What to do about a skipped board part (the details box of its row and of the Removed line it explains).
_CAUSE_FIX = {
    "excluded": "Excluded from BOM in KiCad: clear 'Exclude from bill of materials' on the symbol, "
    "then Refresh from board.",
    "dnp": "DNP: tick Include DNP parts in Settings (it applies at once) or clear 'Do not populate' on the "
    "symbol and Refresh from board.",
    "not_in_schematic": "Not in the schematic (board only): add the symbol to the schematic and update the "
    "board from it, then Refresh from board.",
}

_NO_FIELD_FIX = (
    "Fill the footprint's InvenTree ID field in KiCad (Symbol Properties) with the part's IPN or ID, "
    "then Refresh from board."
)


@dataclass(frozen=True)
class RemovedExplanation:
    """Why a server-only line is not really "not on the board": the board part that stands for it."""

    text: str  # one short sentence for the Note column and the confirmation
    fix: str  # what to do about it
    include_refs: tuple[str, ...] = ()  # the skipped parts that would make the line match (right-click)


def explain_removed(entry: DiffEntry, skipped: Iterable[SkippedPart]) -> RemovedExplanation | None:
    """Say so when a Removed server line belongs to a skipped board part, else None.

    A skipped part belongs to the line when its InvenTree ID resolved to the line's part, or when its
    designator is one the line lists. Examples: ``on the board as SH1 but excluded from BOM``,
    ``SH1 on the board has no InvenTree ID field``.
    """
    s = entry.server
    if s is None:
        return None
    line_refs = ref_set(s.reference)
    by_part = [p for p in skipped if p.part is not None and p.part.pk == entry.sub_part]
    by_ref = [p for p in skipped if p.ref in line_refs and p not in by_part]
    if not by_part and not by_ref:
        return None
    sentences: list[str] = []
    fixes: list[str] = []
    if by_part:
        refs = ", ".join(sorted((p.ref for p in by_part), key=natural_key))
        causes = {p.cause for p in by_part}
        if len(causes) == 1:
            sentences.append(f"on the board as {refs} but {_CAUSE_PHRASE[next(iter(causes))]}")
        else:
            each = ", ".join(f"{p.ref} ({_CAUSE_PHRASE[p.cause]})" for p in by_part)
            sentences.append(f"on the board as {each}, none of them in the BOM")
        fixes += [_CAUSE_FIX[c] for c in sorted(causes)]
    for p in by_ref:
        if not p.key:
            sentences.append(f"{p.ref} on the board has no InvenTree ID field")
            fixes.append(_NO_FIELD_FIX)
        else:
            sentences.append(
                f"{p.ref} on the board is {_CAUSE_PHRASE[p.cause]} and its ID {p.key} is another part"
            )
        fixes.append(_CAUSE_FIX[p.cause])
    return RemovedExplanation(
        "; ".join(sentences),
        " ".join(dict.fromkeys(fixes)),
        tuple(sorted((p.ref for p in by_part), key=natural_key)),
    )


def _removed_row(entry: DiffEntry, why: RemovedExplanation | None = None) -> DisplayRow:
    """Row for a server line the board does not have (Overwrite deletes it); ``why``: a skipped part is it."""
    s = entry.server
    assert s is not None
    detail = entry.part
    refs = s.reference
    first = refs.split(",")[0].strip() if refs else ""
    details = [
        f"On the server only: {why.text if why else (entry.message or 'not on the board')}. "
        "Overwrite deletes "
        "this line (unless you choose to keep existing lines in the confirmation).",
        f"Part: {entry.label}",
        f"Server quantity {_qty_text(s.quantity)}, references: {refs or '(none)'}",
        f"Server note: {s.note}" if s.note else "No note on the line.",
    ]
    if why is not None:
        details.insert(1, f"How to keep it: {why.fix}")
        if why.include_refs:
            details.insert(
                2,
                f"Or right-click this line and choose Include {', '.join(why.include_refs)} anyway "
                "(this upload only; KiCad is not changed).",
            )
    return DisplayRow(
        kind=RowKind.REMOVED,
        status=RowStatus.REMOVED,
        ipn=detail.ipn if detail else f"part {s.sub_part}",
        name=detail.name if detail else "",
        qty=_qty_text(s.quantity),
        refs=refs,
        value="",
        footprint="",
        note=why.text if why else (s.note or entry.message),
        details=tuple(details),
        first_ref=first,
        qty_sort=float(s.quantity),
        include_refs=why.include_refs if why else (),
    )


def _skipped_row(p: SkippedPart, included: bool = False) -> DisplayRow:
    """Row for one board part that is not in the BOM (or put into this upload by hand, ``included``)."""
    ipn = p.part.ipn if p.part is not None else p.key
    if included:
        head = [
            f"Included manually for this upload although it is {_CAUSE_KICAD[p.cause]}. "
            "KiCad is not changed.",
            "Right-click the row and choose Don't include to take it out again.",
        ]
    else:
        head = [
            f"Not in the BOM: {p.reason}.",
            _CAUSE_FIX[p.cause],
            "Or right-click the row and choose Include in this upload anyway (this upload only; KiCad is "
            "not changed).",
            "Or choose Ignore if it has no part in InvenTree (a jumper): that is remembered for this board.",
        ]
    details = [
        *head,
        f"Designator: {p.ref}",
        f"Board value / footprint: {p.value or '-'} / {p.footprint or '-'}",
        (
            f"InvenTree ID: {p.key}" + (f" ({p.part.label}, part {p.part.pk})" if p.part is not None else "")
            if p.key
            else "InvenTree ID: (none)"
        ),
    ]
    return DisplayRow(
        kind=RowKind.SKIPPED,
        status=RowStatus.SKIPPED,
        ipn=ipn or "\u2014",
        name=p.part.name if p.part is not None else "",
        qty="1",
        refs=p.ref,
        value=p.value,
        footprint=p.footprint,
        note=f"+ included manually ({_CAUSE_KICAD[p.cause]})" if included else p.reason,
        details=tuple(details),
        first_ref=p.ref,
        qty_sort=1.0,
        part_pk=p.part.pk if p.part is not None else None,
        include_refs=() if included else (p.ref,),
        undo_refs=(p.ref,) if included else (),
        ignore_refs=() if included else (p.ref,),
    )


def _ignored_row(p: SkippedPart) -> DisplayRow:
    """Row for a board part the user ignores (shown in the Skipped view only)."""
    details = [
        "Ignored by you: this part has no part in InvenTree and is left out of every count and of the "
        "upload. KiCad is not changed.",
        "Right-click the row and choose Stop ignoring to take it back.",
        f"Without the mark it would be: {p.was or 'unmatched'}.",
        f"Designator: {p.ref}",
        f"Board value / footprint: {p.value or '-'} / {p.footprint or '-'}",
        f"InvenTree ID: {p.key}" if p.key else "InvenTree ID: (none)",
    ]
    return DisplayRow(
        kind=RowKind.IGNORED,
        status=RowStatus.IGNORED,
        ipn=p.key or "\u2014",
        name="",
        qty="1",
        refs=p.ref,
        value=p.value,
        footprint=p.footprint,
        note=p.reason,
        details=tuple(details),
        first_ref=p.ref,
        qty_sort=1.0,
        unignore_refs=(p.ref,),
    )


def skipped_rows(result: BomResult | None) -> list[DisplayRow]:
    """One row per board part left out of the BOM (DNP, excluded, board-only), sorted by designator."""
    if result is None:
        return []
    rows = [_skipped_row(p) for p in result.skipped] + [_skipped_row(p, True) for p in result.forced]
    rows += [_ignored_row(p) for p in result.ignored]
    return sorted(rows, key=lambda r: natural_key(r.first_ref))


def removed_explanations(
    diff: BomDiff | None, skipped: Iterable[SkippedPart]
) -> dict[int, RemovedExplanation]:
    """The explanations of the Removed lines of ``diff``, keyed by the server line's pk."""
    if diff is None:
        return {}
    skipped = list(skipped)
    out: dict[int, RemovedExplanation] = {}
    for e in diff.removed:
        why = explain_removed(e, skipped) if e.server is not None else None
        if why is not None and e.server is not None:
            out[e.server.pk] = why
    return out


def build_rows(result: BomResult | None, diff: BomDiff | None, compress: bool = False) -> list[DisplayRow]:
    """All table rows: matched lines, then unmatched groups, then server-only lines."""
    if result is None:
        return []
    by_line: dict[int, DiffEntry] = {}
    if diff is not None:
        for entry in diff.added + diff.changed + diff.unchanged + diff.errors:
            if entry.board is not None:
                by_line[id(entry.board)] = entry
    forced = {p.ref: p for p in result.forced}
    stale = frozenset(result.stale_ignored)
    rows = [_line_row(ln, by_line.get(id(ln)), compress, forced, stale) for ln in result.lines]
    rows += [_unmatched_row(u, compress) for u in result.unmatched]
    if diff is not None:
        why = removed_explanations(diff, result.skipped)
        rows += [_removed_row(e, why.get(e.server.pk)) for e in diff.removed if e.server is not None]
    return rows


def unchecked_rows(
    parts: list[BoardPart], id_field: str, include_dnp: bool = False, compress: bool = False
) -> list[DisplayRow]:
    """Board parts grouped by their ID field, for when InvenTree could not be asked (no lookup was made)."""
    wanted = id_field.strip().lower()
    groups: dict[tuple[str, str], list[BoardPart]] = {}
    for p in parts:
        if p.exclude_from_bom or not p.in_schematic or (p.dnp and not include_dnp):
            continue
        key = next((v.strip() for n, v in p.fields.items() if n.strip().lower() == wanted and v.strip()), "")
        groups.setdefault((key, "" if key else f"{p.value} | {p.footprint}"), []).append(p)
    rows = []
    for (key, _fallback), members in groups.items():
        refs = sorted((m.ref for m in members), key=natural_key)
        values = sorted({m.value for m in members if m.value})
        prints = sorted({m.footprint for m in members if m.footprint})
        rows.append(
            DisplayRow(
                kind=RowKind.UNCHECKED,
                status=RowStatus.UNCHECKED,
                ipn=key or "\u2014",
                name="",
                qty=_qty_text(len(refs)),
                refs=_refs_text(refs, compress),
                value=", ".join(values),
                footprint=", ".join(prints),
                note="not looked up in InvenTree",
                details=(
                    "These board parts were not compared with InvenTree because of the problem shown above.",
                    f"Designators ({len(refs)}): {', '.join(refs)}",
                ),
                first_ref=refs[0],
                qty_sort=float(len(refs)),
            )
        )
    rows.sort(key=lambda r: natural_key(r.first_ref))
    return rows


_LEFT_OUT = (RowKind.SKIPPED, RowKind.IGNORED)  # rows only the Skipped view lists


def filter_rows(rows: list[DisplayRow], mode: FilterMode) -> list[DisplayRow]:
    """Keep what the chosen toggle shows."""
    if mode is FilterMode.PROBLEMS:
        return [r for r in rows if r.is_problem and r.kind not in _LEFT_OUT]
    if mode is FilterMode.CHANGES:
        return [r for r in rows if r.is_change]
    if mode is FilterMode.SKIPPED:
        return [r for r in rows if r.is_skipped]
    return [r for r in rows if r.kind not in _LEFT_OUT]


def sort_rows(rows: list[DisplayRow], column: int, descending: bool = False) -> list[DisplayRow]:
    """Sort by a column index of :data:`COLUMNS` (references and IPNs use natural order: R2 before R10)."""
    keys = {
        0: lambda r: _STATUS_ORDER.index(r.status),
        1: lambda r: natural_key(r.ipn),
        2: lambda r: r.name.lower(),
        3: lambda r: r.qty_sort,
        4: lambda r: natural_key(r.first_ref),
        5: lambda r: natural_key(r.value),
        6: lambda r: r.footprint.lower(),
        7: lambda r: r.note.lower(),
    }
    # Natural order of the first designator breaks ties, so equal values keep a stable, readable order.
    return sorted(rows, key=lambda r: (keys[column](r), natural_key(r.first_ref)), reverse=descending)


def summary_text(result: BomResult | None, board_part_count: int) -> str:
    """The chips line: ``38 parts on board · 12 BOM lines · 3 unmatched (skipped) · 2 DNP``."""
    if result is None:
        return f"{board_part_count} parts on board" if board_part_count else ""
    pieces = [f"{board_part_count} parts on board", f"{len(result.lines)} BOM lines"]
    n_unmatched = sum(u.quantity for u in result.unmatched)
    if n_unmatched:
        pieces.append(f"{n_unmatched} unmatched (skipped)")
    dnp = sum(1 for s in result.skipped if s.reason.startswith("DNP"))
    other = len(result.skipped) - dnp
    if dnp:
        pieces.append(f"{dnp} DNP")
    if other:
        pieces.append(f"{other} excluded")
    if result.ignored:
        pieces.append(f"{len(result.ignored)} ignored")
    return " · ".join(pieces)


def change_summary(diff: BomDiff, unmatched_parts: int, ignored_parts: int = 0) -> str:
    """Return the counts as worded in the confirmation (``+5 added, ~2 changed, ...``)."""
    pieces = [
        f"+{len(diff.added)} added",
        f"~{len(diff.changed)} changed",
        f"{MINUS}{len(diff.removed)} removed",
    ]
    if diff.kept:
        pieces.append(f"{len(diff.kept)} existing line{'s' if len(diff.kept) != 1 else ''} kept")
    if unmatched_parts:
        pieces.append(f"{unmatched_parts} unmatched skipped")
    if ignored_parts:
        pieces.append(f"{ignored_parts} ignored")
    return ", ".join(pieces) + "."


def ref_change_text(server_refs: str, board_refs: Iterable[str]) -> str:
    """Designators that come and go: ``+R5, −R2`` (empty when the sets are equal)."""
    old, new = ref_set(server_refs), frozenset(board_refs)
    added = sorted(new - old, key=natural_key)
    gone = sorted(old - new, key=natural_key)
    pieces = [f"+{r}" for r in added[:6]] + ([f"+{len(added) - 6} more"] if len(added) > 6 else [])
    pieces += [f"{MINUS}{r}" for r in gone[:6]] + ([f"{MINUS}{len(gone) - 6} more"] if len(gone) > 6 else [])
    return ", ".join(pieces)


def confirm_lines(
    diff: BomDiff,
    skipped: Iterable[SkippedPart] = (),
    forced: Iterable[SkippedPart] = (),
    ignored: Iterable[SkippedPart] = (),
) -> list[str]:
    """The lines of the confirmation list: what is deleted and changed first, then what is added.

    A changed line says what changes: the quantity ``2 → 3`` when it differs and the designators that come and
    go (``+R5, −R2``) when the set differs. A removed line that a skipped board part stands for says so.
    """
    why = removed_explanations(diff, skipped)
    lines = [
        f"{MINUS} {e.label}  (was {e.server.quantity:g})"
        + (f" \u2014 {why[e.server.pk].text}" if e.server.pk in why else "")
        for e in diff.removed
        if e.server
    ]
    for e in diff.changed:
        bits = []
        if e.server is not None and "quantity" in e.changed_fields:
            bits.append(f"qty {e.server.quantity:g} → {e.quantity:g}")
        if e.server is not None and "reference" in e.changed_fields and e.board is not None:
            target_refs = ref_set(e.reference) if e.reference else frozenset(e.board.refs)
            bits.append(f"refs {ref_change_text(e.server.reference, target_refs)}")
        lines.append(f"~ {e.label}  " + ";  ".join(bits))
    lines += [f"+ {e.label}  ×{e.quantity:g}" for e in diff.added]
    lines += [f"= kept: {k}" for k in diff.kept]
    by_cause: dict[str, list[str]] = {}
    for p in forced:
        by_cause.setdefault(p.cause, []).append(p.ref)
    for cause, refs in by_cause.items():
        lines.append(
            f"! included manually, {_CAUSE_KICAD[cause]}: {', '.join(sorted(refs, key=natural_key))}"
        )
    ignored_refs = sorted((p.ref for p in ignored), key=natural_key)
    if ignored_refs:
        lines.append(f"\u25cb ignored by you (no part in InvenTree): {', '.join(ignored_refs)}")
    return lines


@dataclass(frozen=True)
class MenuAction:
    """One entry of the table's context menu; ``hint`` is the help line (why it is off, what it does)."""

    action: str  # "include" | "undo" | "link" | "ignore" | "unignore" | "clear_ignored" | "copy"
    label: str
    enabled: bool = True
    hint: str = ""


def _parts_phrase(refs: list[str]) -> str:
    """``JP1`` for one designator, ``3 parts`` for several."""
    return refs[0] if len(refs) == 1 else f"{len(refs)} parts"


def context_actions(
    rows: list[DisplayRow], link_enabled: bool, ignored_total: int = 0, skipped_view: bool = False
) -> list[MenuAction]:
    """The context menu for the selected ``rows`` (empty for none).

    Parts without an InvenTree part (unmatched or skipped rows) can be ignored, ignored parts taken back, and
    in the Skipped view (``skipped_view``) all ``ignored_total`` ignored parts of the board cleared at once.

    Skipped rows and Removed lines that a skipped part explains can be included in this upload; parts included
    by hand can be taken out again; one unmatched row can be linked (when the link setting is on); any row's
    designators can be copied.
    """
    if not rows:
        return []
    out: list[MenuAction] = []
    inc = sorted({r for row in rows for r in row.include_refs}, key=natural_key)
    undo = sorted({r for row in rows for r in row.undo_refs}, key=natural_key)
    if inc:
        if all(row.kind is RowKind.REMOVED for row in rows):
            label = f"Include {', '.join(inc)} anyway"
        elif len(inc) == 1:
            label = "Include in this upload anyway"
        else:
            label = f"Include {len(inc)} parts in this upload anyway"
        out.append(
            MenuAction("include", label, hint="Take the part into this upload only; KiCad is not changed.")
        )
    if undo:
        out.append(MenuAction("undo", f"Don't include {', '.join(undo)}", hint="Leave it out again."))
    if len(rows) == 1 and rows[0].kind is RowKind.UNMATCHED:
        out.append(
            MenuAction(
                "link",
                "Link part\u2026",
                link_enabled,
                "Pick the InvenTree part for this board line."
                if link_enabled
                else "Turn on \u201cLink unmatched parts by search\u201d in Settings first.",
            )
        )
    ign = sorted({r for row in rows for r in row.ignore_refs}, key=natural_key)
    unign = sorted({r for row in rows for r in row.unignore_refs}, key=natural_key)
    if ign:
        out.append(
            MenuAction(
                "ignore",
                f"Ignore {_parts_phrase(ign)} (no part in InvenTree)",
                hint="For parts like a jumper that have no part: left out of the counts and warnings, "
                "remembered for this board. KiCad is not changed.",
            )
        )
    if unign:
        out.append(
            MenuAction(
                "unignore", f"Stop ignoring {_parts_phrase(unign)}", hint="Treat it as a normal part again."
            )
        )
    if ignored_total and skipped_view:
        out.append(
            MenuAction(
                "clear_ignored",
                f"Clear ignored parts ({ignored_total})",
                hint="Stop ignoring every part of this board that was ignored.",
            )
        )
    out.append(
        MenuAction(
            "copy",
            "Copy references" if len(rows) > 1 or "," in rows[0].refs else "Copy reference",
            hint="Copy the designators to the clipboard.",
        )
    )
    return out


@dataclass(frozen=True)
class ConfirmPlan:
    """What one choice in the confirmation (keep existing lines or not) would do."""

    summary: str
    lines: list[str]


def confirm_plan(
    diff: BomDiff,
    unmatched_parts: int,
    skipped: Iterable[SkippedPart] = (),
    forced: Iterable[SkippedPart] = (),
    ignored: Iterable[SkippedPart] = (),
) -> ConfirmPlan:
    """Counts sentence and list lines of the confirmation for ``diff``.

    ``skipped`` explains removed lines, ``forced`` lists the parts included by hand, ``ignored`` the parts the
    user ignores (listed apart from the unmatched ones).
    """
    ignored = list(ignored)
    return ConfirmPlan(
        change_summary(diff, unmatched_parts, len(ignored)), confirm_lines(diff, skipped, forced, ignored)
    )


def confirm_warning(result: BomResult | None, diff: BomDiff) -> tuple[str, list[str]]:
    """Warning of the confirmation: unmatched board parts while lines would be removed or reduced.

    Returns ``("", [])`` when there is nothing to warn about. The list names the unmatched board lines,
    because server lines that look "removed" may belong to exactly those parts.
    """
    if result is None or not result.unmatched or not diff.at_risk:
        return "", []
    n_parts = sum(u.quantity for u in result.unmatched)
    text = (
        f"{n_parts} board part{'s are' if n_parts != 1 else ' is'} unmatched and skipped; "
        f"{diff.at_risk} server line{'s' if diff.at_risk != 1 else ''} will be removed or reduced "
        "\u2014 some may belong to those parts."
    )
    items = [
        f"{', '.join(u.refs[:4])}{' …' if len(u.refs) > 4 else ''} ({u.key or u.value or '?'}): {u.reason}"
        for u in result.unmatched
    ]
    return text, items


@dataclass(frozen=True)
class UiError:
    """An error to show in the banner; ``kind`` picks the suggested actions."""

    kind: str  # "kicad" | "auth" | "server" | "other"
    message: str


def classify_error(exc: BaseException) -> UiError:
    """Turn an exception from a worker into a banner message."""
    # Imported here so the view-model stays importable without the KiCad reader's optional dependencies.
    from ..kicad_reader import KiCadBusyError, KiCadConnectionError

    if isinstance(exc, (KiCadConnectionError, KiCadBusyError)):
        return UiError("kicad", f"Cannot read the board from KiCad: {exc}")
    if isinstance(exc, AuthError):
        text = str(exc)
        return UiError("auth", (text[:1].upper() + text[1:]) if text else "InvenTree rejected the API token.")
    if isinstance(exc, ConnectionFailed):
        return UiError("server", f"InvenTree is not reachable: {exc}")
    if isinstance(exc, InvenTreeError):
        return UiError("server", f"InvenTree reported a problem: {exc}")
    return UiError("other", f"Unexpected error: {exc.__class__.__name__}: {exc}")


@dataclass(frozen=True)
class Block:
    """A reason the upload cannot happen; ``board`` problems are fixed in KiCad, the rest at the target."""

    text: str
    action: str  # banner action id: "refresh" | "change"
    board: bool = False


def blocking_problem(result: BomResult | None, target: PartInfo | None, diff: BomDiff | None) -> Block | None:
    """The first thing that makes an upload wrong or impossible, or None.

    Board problems come first (a designator on two footprints makes every quantity wrong), then the target
    (locked, inactive, not an assembly), then lines that cannot be written (a part inside its own BOM).
    """
    if result is not None and result.errors:
        more = f" (and {len(result.errors) - 1} more)" if len(result.errors) > 1 else ""
        return Block(result.errors[0] + more, "refresh", board=True)
    if target is not None and target.blocked_reason:
        reason = target.blocked_reason
        text = {
            "locked": f"{short_name(target)} is locked in InvenTree, so its BOM cannot be changed. Unlock it "
            "there or choose another assembly.",
            "inactive": f"{short_name(target)} is inactive in InvenTree. Activate it there or choose "
            "another assembly.",
            "not an assembly": f"{short_name(target)} is not an assembly in InvenTree, so it cannot have "
            "a BOM.",
        }[reason]
        return Block(text, "change")
    if diff is not None and diff.errors:
        e = diff.errors[0]
        more = f" (and {len(diff.errors) - 1} more)" if len(diff.errors) > 1 else ""
        return Block(f"{e.label}: {e.message}{more}. Fix the InvenTree ID of that board part.", "refresh")
    return None


@dataclass(frozen=True)
class Banner:
    """What the status banner shows; ``actions`` are ids handled by the frame (``retry`` / ``settings``)."""

    kind: str  # "info" | "warn" | "error" | "ok"
    text: str
    actions: tuple[str, ...] = ()


def banner_for(
    *,
    error: UiError | None,
    configured: bool,
    loading: str,
    target_label: str,
    diff: BomDiff | None,
    line_count: int,
    block: Block | None = None,
    notice: str = "",
    warnings: tuple[str, ...] = (),
    unmatched_parts: int = 0,
    explained_removed: int = 0,
) -> Banner | None:
    """Decide the banner: errors first, then set-up hints, then what the existing BOM means.

    ``block`` is a reason the upload cannot happen (see :func:`blocking_problem`), ``notice`` a one-off
    message
    such as "the BOM changed meanwhile", ``warnings`` the board's non-blocking warnings and
    ``explained_removed`` the number of Removed lines whose part is on the board but skipped.
    """
    if error is not None:
        if error.kind == "auth":
            return Banner("error", error.message, ("settings", "retry"))
        if error.kind == "kicad":
            return Banner("error", error.message, ("retry",))
        return Banner("error", error.message, ("retry", "settings"))
    if not configured:
        return Banner(
            "info",
            "Enter the InvenTree server address and an API token in Settings to match the board's parts.",
            ("settings",),
        )
    if loading:
        return Banner("info", loading)
    if block is not None and block.board:
        return Banner("error", block.text, (block.action,))
    if not target_label:
        return Banner("info", "Search for the InvenTree assembly that should receive this BOM.")
    if block is not None:
        return Banner("error", block.text, (block.action,))
    if diff is None:
        return None
    # One-off notice and the board's other warnings go in front of / behind the normal sentence.
    tail = (" ⚠ " + "; ".join(warnings) + ".") if warnings else ""
    lead = f"{notice} " if notice else ""
    if diff.is_empty_server:
        text = f"{target_label} has no BOM yet. Upload BOM adds {line_count} lines."
        if diff.errors:
            text += f" {len(diff.errors)} line(s) cannot be uploaded (see the table)."
        return Banner("warn" if notice else "info", lead + text + tail)
    n = diff.server_line_count
    if not diff.has_changes:
        return Banner(
            "warn" if notice else "ok", lead + "The InvenTree BOM already matches the board." + tail
        )
    text = (
        f"{target_label} already has a BOM with {n} line{'s' if n != 1 else ''}. The differences are shown "
        "below; Overwrite makes the InvenTree BOM match the board (unchanged lines keep their notes)."
    )
    if unmatched_parts and diff.at_risk:
        text += (
            f" {unmatched_parts} board part{'s are' if unmatched_parts != 1 else ' is'} unmatched and "
            "skipped, "
            f"so {diff.at_risk} server line{'s' if diff.at_risk != 1 else ''} would be removed or reduced: "
            "the confirmation lets you keep existing lines."
        )
    if explained_removed:
        text += (
            f" {explained_removed} removed line{'s are' if explained_removed != 1 else ' is'} on the board "
            "but "
            "skipped (DNP, excluded or without an ID): the Note column says why, the Skipped view lists them."
        )
    return Banner("warn", lead + text + tail)


@dataclass(frozen=True)
class ButtonState:
    """State of the primary button."""

    label: str
    enabled: bool
    tooltip: str
    warning: bool = False  # styled as a destructive action (Overwrite)


def primary_button(
    *,
    busy: bool,
    uploading: bool,
    has_result: bool,
    has_target: bool,
    diff: BomDiff | None,
    has_error: bool,
    blocked: str = "",
    configured: bool = True,
    loading_text: str = "",
    error_text: str = "",
    target_label: str = "",
    unsaved: bool = False,
) -> ButtonState:
    """Label, enabled state and tooltip of the Upload / Overwrite button.

    The tooltip always says why the button is off (one sentence; the banner's own text where there is one:
    ``blocked``, ``error_text``) or, when it is on, what pressing it does. ``unsaved`` adds that the Settings
    page has edits this upload does not use.
    """
    state = _primary_state(
        busy, uploading, has_result, has_target, diff, has_error, blocked, configured, loading_text,
        error_text, target_label,
    )  # fmt: skip
    if unsaved:
        state = dataclasses.replace(
            state, tooltip=state.tooltip + " (Settings have unsaved changes: they are not used until saved.)"
        )
    return state


def _primary_state(
    busy: bool,
    uploading: bool,
    has_result: bool,
    has_target: bool,
    diff: BomDiff | None,
    has_error: bool,
    blocked: str,
    configured: bool,
    loading_text: str,
    error_text: str,
    target_label: str,
) -> ButtonState:
    """The button's state without the unsaved-settings note (see :func:`primary_button`)."""
    where = f" {target_label}" if target_label else " the assembly"
    if uploading:
        return ButtonState(
            "Uploading…", False, "An upload is running: wait for it to finish or press Cancel upload."
        )
    if busy:
        wait = loading_text.rstrip(".…")
        return ButtonState(
            "Upload BOM",
            False,
            f"Please wait: {wait}…" if wait else "Please wait until the data has been loaded.",
        )
    if has_error:
        return ButtonState(
            "Upload BOM",
            False,
            (error_text + " " if error_text else "") + "Use Retry or Settings in the banner.",
        )
    if not configured:
        return ButtonState(
            "Upload BOM", False, "Enter the InvenTree server address and API token in Settings first."
        )
    if blocked:
        return ButtonState("Upload BOM", False, blocked)
    if not has_result:
        return ButtonState("Upload BOM", False, "The board has not been read yet: use Refresh from board.")
    if not has_target:
        return ButtonState("Upload BOM", False, "Choose the InvenTree assembly that gets the BOM first.")
    if diff is None:
        return ButtonState("Upload BOM", False, "The assembly's BOM has not been loaded yet.")
    if diff.is_empty_server:
        if not diff.added:
            return ButtonState("Upload BOM", False, "No board part is matched to an InvenTree part.")
        n = len(diff.added)
        return ButtonState("Upload BOM", True, f"Adds {n} line{'s' if n != 1 else ''} to{where}.")
    if not diff.has_changes:
        return ButtonState(
            "Overwrite BOM…",
            False,
            "Nothing to upload: the InvenTree BOM already matches the board.",
            True,
        )
    return ButtonState(
        "Overwrite BOM…",
        True,
        f"Overwrites{where}: {change_summary(diff, 0)[:-1]}. You are asked to confirm first.",
        True,
    )


@dataclass
class UploadProgress:
    """Progress of a running upload for the gauge and status text."""

    done: int = 0
    total: int = 0
    text: str = ""
    cancelling: bool = field(default=False)

    @property
    def fraction(self) -> float:
        """0..1 (0 while the total is unknown)."""
        return self.done / self.total if self.total else 0.0


def short_name(part: PartInfo) -> str:
    """``PCBA-DEMO Rev A``: the IPN (or name) and the revision, for sentences."""
    base = part.ipn or part.name or f"part {part.pk}"
    return f"{base} Rev {part.revision}" if part.revision else base


def part_web_url(server_url: str, pk: int) -> str:
    """Address of a part's page in InvenTree's web UI (1.x: ``/web/part/<pk>/``).

    Built from the client's normalised base address, so an address typed with a trailing ``/api`` or slash
    still leads to the web interface.
    """
    try:
        base = normalize_base_url(server_url)
    except InvalidServerURL:
        base = server_url.rstrip("/")
    return f"{base}/web/part/{int(pk)}/"


def rows_to_csv(rows: list[DisplayRow]) -> str:
    """The board's side of the table as CSV (server-only rows left out; formulas neutralised)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["IPN", "Name", "Quantity", "References", "Value", "Footprint", "Status", "Note"])
    for r in rows:
        if r.kind is RowKind.REMOVED:
            continue
        qty = r.qty.split("\u2192")[-1].strip()
        status = r.status.value.split(" ", 1)[-1]
        w.writerow([csv_safe(c) for c in (r.ipn, r.name, qty, r.refs, r.value, r.footprint, status, r.note)])
    return buf.getvalue()
