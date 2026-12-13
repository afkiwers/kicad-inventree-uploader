"""Turn the board's footprints into BOM lines keyed by InvenTree part (pure logic, no I/O)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from .models import (
    BoardPart,
    BomLine,
    BomResult,
    PartInfo,
    ResolveFailure,
    SkippedPart,
    UnmatchedLine,
    natural_key,
)

_REF_NUM = re.compile(r"^(.*?)(\d+)$")
_REF_RANGE = re.compile(r"^(.*?)(\d+)\s*-\s*(.*?)(\d+)$")
_REF_SPLIT = re.compile(r"[,;\s]+")


def field_names(parts: Iterable[BoardPart]) -> list[str]:
    """Sorted (case-insensitively) names of every footprint field on the board, for the settings dropdown."""
    names = {name for p in parts for name in p.fields if name.strip()}
    return sorted(names, key=str.lower)


def compress_refs(refs: Iterable[str]) -> str:
    """Designators as text, collapsing runs of three or more consecutive numbers with one prefix.

    ``["R1", "R2", "R3", "R5"]`` -> ``"R1-R3, R5"``. Two in a row stay separate (``R1, R2``): a range would
    not be shorter. Designators without a trailing number stay as they are.
    """
    ordered = sorted(set(refs), key=natural_key)
    out: list[str] = []
    i = 0
    while i < len(ordered):
        m = _REF_NUM.match(ordered[i])
        j = i
        if m:
            prefix, num = m.group(1), int(m.group(2))
            # Extend the run while the next designator has the same prefix and the next number.
            while j + 1 < len(ordered):
                n = _REF_NUM.match(ordered[j + 1])
                if not n or n.group(1) != prefix or int(n.group(2)) != num + (j + 1 - i):
                    break
                j += 1
        if j - i >= 2:
            out.append(f"{ordered[i]}-{ordered[j]}")
        else:
            out.extend(ordered[i : j + 1])
        i = j + 1
    return ", ".join(out)


def plain_refs(refs: Iterable[str]) -> str:
    """Designators naturally sorted and comma separated (the default for InvenTree's reference field)."""
    return ", ".join(sorted(refs, key=natural_key))


def expand_refs(text: str) -> list[str]:
    """Split a reference string into designators, expanding same-prefix ranges (``R1-R3`` -> R1, R2, R3).

    Accepts commas, semicolons and whitespace as separators. A token such as ``A-1`` (not a same-prefix range)
    is kept as one designator. Ranges are expanded only when ascending and under 10 000 entries.
    """
    out: list[str] = []
    for token in _REF_SPLIT.split(text.strip()):
        if not token:
            continue
        m = _REF_RANGE.match(token)
        if m and m.group(1) == m.group(3) and m.group(1) != "":
            lo, hi = int(m.group(2)), int(m.group(4))
            if lo <= hi and hi - lo < 10_000:
                width = len(m.group(2)) if m.group(2).startswith("0") else 0
                out.extend(f"{m.group(1)}{n:0{width}d}" for n in range(lo, hi + 1))
                continue
        out.append(token)
    return out


def ref_set(text: str) -> frozenset[str]:
    """Return the set of designators a reference string stands for (``R1-R3`` equals ``R1, R2, R3``)."""
    return frozenset(expand_refs(text))


def _field_value(part: BoardPart, wanted_lower: str) -> str:
    """Value of the field called ``wanted`` (case-insensitive), stripped; "" when missing or blank."""
    for name, value in part.fields.items():
        if name.strip().lower() == wanted_lower:
            return (value or "").strip()
    return ""


def build_lines(
    parts: list[BoardPart],
    id_field: str,
    resolved: dict[str, PartInfo | ResolveFailure],
    *,
    include_dnp: bool = False,
    manual_links: dict[str, PartInfo] | None = None,
    force_include: frozenset[str] = frozenset(),
    ignore: frozenset[str] = frozenset(),
) -> BomResult:
    """Group the board's parts into BOM lines.

    ``id_field`` names the footprint field holding the InvenTree ID (pk or IPN); ``resolved`` maps each ID
    string found on the board to a part or a failure (:meth:`InvenTreeClient.resolve`). ``manual_links``
    maps an :attr:`UnmatchedLine.group_id` to a part the user chose by search; such a group counts as matched.
    ``force_include`` names designators of parts that would be skipped (excluded, DNP, not in the schematic)
    but are taken like any other part for this run; they are listed in :attr:`BomResult.forced`.

    ``ignore`` names designators the user marked as "no part in InvenTree" (a jumper): such a part that would
    be skipped or unmatched is listed in :attr:`BomResult.ignored` instead and counts as neither. A part that
    now resolves to an InvenTree part is NOT ignored: it is uploaded and its line carries a warning.

    Always skipped: parts excluded from the BOM and parts not in the schematic. DNP parts are skipped unless
    ``include_dnp``. Matched parts are grouped by InvenTree part (two IDs naming one part merge).
    """
    manual_links = manual_links or {}
    wanted = id_field.strip().lower()
    skipped: list[SkippedPart] = []
    forced: list[SkippedPart] = []
    ignored: list[SkippedPart] = []
    stale_ignored: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    # Candidates: (part, key) after the skip rules.
    kept: list[tuple[BoardPart, str]] = []
    seen_refs: dict[str, int] = {}
    for p in parts:
        if p.exclude_from_bom or not p.in_schematic or (p.dnp and not include_dnp):
            if p.exclude_from_bom:
                reason = "excluded from BOM"
            elif not p.in_schematic:
                reason = "not in schematic"
            else:
                reason = "DNP (do not populate)"
            # The ID is kept (and its part, when it resolved) so the window can say what a skipped part is.
            key = _field_value(p, wanted)
            found = resolved.get(key) if key else None
            entry = SkippedPart(
                p.ref, reason, p.value, p.footprint, key, found if isinstance(found, PartInfo) else None
            )
            if p.ref in force_include:
                forced.append(entry)
                kept.append((p, key))
                seen_refs[p.ref] = seen_refs.get(p.ref, 0) + 1
            elif p.ref in ignore:
                ignored.append(_ignored(p, key, found, f"skipped: {reason.split(' (')[0]}"))
            else:
                skipped.append(entry)
        else:
            kept.append((p, _field_value(p, wanted)))
            seen_refs[p.ref] = seen_refs.get(p.ref, 0) + 1
    for ref, n in sorted(seen_refs.items(), key=lambda kv: natural_key(kv[0])):
        # A multi-unit symbol is ONE footprint, so a repeated designator is a real annotation error.
        if not ref.strip() or ref.strip().endswith("?"):
            what = f"{ref} is not annotated" if ref.strip() else "a footprint has no reference designator"
            errors.append(f"{what} — annotate the schematic in KiCad, then Refresh")
            warnings.append(what)
        elif n > 1:
            errors.append(f"{ref} is used by {n} footprints — fix the annotation in KiCad, then Refresh")
            warnings.append(f"designator {ref} is used by {n} footprints")

    # Collect per matched part / per unmatched group.
    matched: dict[int, dict] = {}
    unmatched: dict[str, dict] = {}
    for p, key in kept:
        target = resolved.get(key) if key else None
        reason = ""
        manual = False
        if isinstance(target, PartInfo):
            pass
        else:
            if not key:
                reason = f"no {id_field} field"
            elif isinstance(target, ResolveFailure):
                reason = target.reason
            else:
                reason = "not found"
            if (
                p.ref in ignore and p.ref not in force_include
            ):  # the user's mark wins over a link made for the part's group
                ignored.append(_ignored(p, key, None, f"unmatched, {reason}"))
                continue
            group_id = key or f"{p.value} | {p.footprint}"
            link = manual_links.get(group_id)
            if link is not None:
                target, manual = link, True
            else:
                cands = target.candidates if isinstance(target, ResolveFailure) else ()
                g = unmatched.setdefault(
                    group_id, {"key": key, "reason": reason, "parts": [], "candidates": cands}
                )
                g["parts"].append(p)
                continue
        g = matched.setdefault(target.pk, {"part": target, "keys": [], "parts": [], "manual": False})
        if key and key not in g["keys"]:
            g["keys"].append(key)
        g["parts"].append(p)
        g["manual"] = g["manual"] or manual

    lines: list[BomLine] = []
    for g in matched.values():
        part: PartInfo = g["part"]
        members: list[BoardPart] = g["parts"]
        values = _distinct(m.value for m in members)
        footprints = _distinct(m.footprint for m in members)
        line_warnings: list[str] = []
        if len(values) > 1:
            line_warnings.append("different values on one part: " + ", ".join(values))
        if len(footprints) > 1:
            line_warnings.append("different footprints on one part: " + ", ".join(footprints))
        if not part.active:
            line_warnings.append("part is inactive in InvenTree")
        if not part.component:
            line_warnings.append("part is not marked as a component in InvenTree")
        stale = sorted((m.ref for m in members if m.ref in ignore), key=natural_key)
        stale_ignored.extend(stale)
        if stale:
            line_warnings.append(
                f"{', '.join(stale)} marked as ignored but now has an InvenTree part: uploaded anyway "
                "(right-click, Stop ignoring, to remove the mark)"
            )
        lines.append(
            BomLine(
                part=part,
                key=sorted(g["keys"], key=natural_key)[0] if g["keys"] else "",
                refs=sorted((m.ref for m in members), key=natural_key),
                value=values[0] if values else "",
                footprint=footprints[0] if footprints else "",
                warnings=line_warnings,
                linked_manually=g["manual"],
            )
        )
    lines.sort(key=lambda ln: natural_key(ln.refs[0]))

    unmatched_lines = []
    for g in unmatched.values():
        members = g["parts"]
        values, footprints = _distinct(m.value for m in members), _distinct(m.footprint for m in members)
        unmatched_lines.append(
            UnmatchedLine(
                key=g["key"],
                reason=g["reason"],
                candidates=g["candidates"],
                refs=sorted((m.ref for m in members), key=natural_key),
                value=", ".join(values),
                footprint=", ".join(footprints),
            )
        )
    unmatched_lines.sort(key=lambda u: natural_key(u.refs[0]))
    return BomResult(
        lines=lines,
        unmatched=unmatched_lines,
        skipped=skipped,
        forced=forced,
        ignored=sorted(ignored, key=lambda s: natural_key(s.ref)),
        stale_ignored=sorted(stale_ignored, key=natural_key),
        warnings=warnings,
        errors=errors,
    )


def _ignored(p: BoardPart, key: str, found: object, was: str) -> SkippedPart:
    """Build the record of a part the user ignores; ``was`` says what it would be otherwise."""
    return SkippedPart(
        p.ref,
        "ignored by you",
        p.value,
        p.footprint,
        key,
        found if isinstance(found, PartInfo) else None,
        was,
    )


def _distinct(items: Iterable[str]) -> list[str]:
    """Distinct non-blank strings in first-seen order."""
    out: list[str] = []
    for s in items:
        s = (s or "").strip()
        if s and s not in out:
            out.append(s)
    return out
