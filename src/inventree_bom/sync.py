"""Apply a :class:`~inventree_bom.diff.BomDiff` to the server and report what happened."""

from __future__ import annotations

import csv
import enum
import io
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .diff import BomDiff, DiffEntry, diff_bom
from .inventree_api import InvenTreeError
from .models import BomLine, BomResult, PartInfo, ServerBomItem

log = logging.getLogger("inventree_bom")


class BomWriter(Protocol):
    """The client methods :func:`apply` needs (satisfied by ``InvenTreeClient``; fakes in tests)."""

    def create_bom_item(
        self, part: int, sub_part: int, quantity: float, reference: str, note: str = ""
    ) -> Any:
        """Create a BOM line."""

    def update_bom_item(self, pk: int, **fields: Any) -> Any:
        """Patch a BOM line."""

    def delete_bom_item(self, pk: int) -> None:
        """Delete a BOM line."""

    def validate_bom(self, part_pk: int) -> Any:
        """Validate the BOM."""


class StepStatus(enum.Enum):
    """Outcome of one step."""

    OK = "ok"
    FAILED = "failed"
    NOT_DONE = "not done"  # cancelled before it ran


@dataclass(frozen=True)
class StepResult:
    """One create / update / delete and how it went (``message`` is the server's text on failure)."""

    action: str  # "create" | "update" | "delete"
    label: str
    status: StepStatus
    quantity: float = 0.0
    reference: str = ""
    message: str = ""


@dataclass
class UploadReport:
    """Everything an upload did, did not do and left alone."""

    target: str = ""
    steps: list[StepResult] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    skipped: list[str] = field(
        default_factory=list
    )  # board parts not uploaded (unmatched, DNP, ...), with reason
    kept: list[str] = field(default_factory=list)  # server lines left alone on purpose (add-and-update mode)
    # Board parts the user put into this upload by hand ("SH1: included manually though excluded ...").
    included: list[str] = field(default_factory=list)
    # Board parts the user chose to ignore (no part in InvenTree): neither uploaded nor "not uploaded".
    ignored: list[str] = field(default_factory=list)
    cancelled: bool = False
    validated: bool | None = None  # None: not requested / not attempted
    validate_message: str = ""

    def _by(self, action: str, status: StepStatus) -> list[StepResult]:
        """Return the steps with the given action and status."""
        return [s for s in self.steps if s.action == action and s.status is status]

    @property
    def created(self) -> list[StepResult]:
        """Lines created."""
        return self._by("create", StepStatus.OK)

    @property
    def updated(self) -> list[StepResult]:
        """Lines updated."""
        return self._by("update", StepStatus.OK)

    @property
    def deleted(self) -> list[StepResult]:
        """Lines deleted."""
        return self._by("delete", StepStatus.OK)

    @property
    def failed(self) -> list[StepResult]:
        """Steps the server refused."""
        return [s for s in self.steps if s.status is StepStatus.FAILED]

    @property
    def not_done(self) -> list[StepResult]:
        """Steps never run because of Cancel."""
        return [s for s in self.steps if s.status is StepStatus.NOT_DONE]

    @property
    def ok(self) -> bool:
        """True when nothing failed and nothing was cancelled."""
        return not self.failed and not self.cancelled

    def summary(self) -> str:
        """One line: ``3 created, 1 updated, 0 deleted, 5 unchanged, 1 failed``."""
        text = (
            f"{len(self.created)} created, {len(self.updated)} updated, {len(self.deleted)} deleted, "
            f"{len(self.unchanged)} unchanged, {len(self.failed)} failed"
        )
        if self.cancelled:
            text += f", cancelled ({len(self.not_done)} steps not done)"
        return text

    def to_markdown(self) -> str:
        """Render the report as Markdown (for pasting into a ticket or a chat)."""
        lines = [f"# BOM upload{': ' + self.target if self.target else ''}", "", self.summary(), ""]
        if self.cancelled:
            lines += ["**Cancelled by the user**: the steps marked not done were not run.", ""]
        if self.validated is not None:
            lines += [
                f"BOM validation: {'done' if self.validated else 'failed'}"
                f"{' (' + self.validate_message + ')' if self.validate_message else ''}",
                "",
            ]
        if self.steps:
            lines += ["| Action | Part | Qty | Reference | Result |", "|---|---|---|---|---|"]
            for s in self.steps:
                result = s.status.value + (f": {s.message}" if s.message else "")
                lines.append(
                    f"| {s.action} | {_md(s.label)} | {s.quantity:g} | {_md(s.reference)} | {_md(result)} |"
                )
            lines.append("")
        if self.kept:
            lines += (
                ["## Kept on the server (not removed or reduced)", ""]
                + [f"- {_md(u)}" for u in self.kept]
                + [""]
            )
        if self.unchanged:
            lines += ["## Unchanged", ""] + [f"- {_md(u)}" for u in self.unchanged] + [""]
        if self.included:
            lines += ["## Included manually", ""] + [f"- {_md(u)}" for u in self.included] + [""]
        if self.ignored:
            lines += ["## Ignored (no part in InvenTree)", ""] + [f"- {_md(u)}" for u in self.ignored] + [""]
        if self.skipped:
            lines += ["## Not uploaded", ""] + [f"- {_md(u)}" for u in self.skipped] + [""]
        return "\n".join(lines)

    def to_csv(self) -> str:
        """Render the report as CSV; cells starting with ``= + - @`` get a leading quote."""
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["action", "part", "quantity", "reference", "status", "message"])
        rows = [
            [s.action, s.label, f"{s.quantity:g}", s.reference, s.status.value, s.message] for s in self.steps
        ]
        rows += [["none", u, "", "", "unchanged", ""] for u in self.unchanged]
        rows += [["none", u, "", "", "included manually", ""] for u in self.included]
        rows += [["none", u, "", "", "ignored", ""] for u in self.ignored]
        rows += [["none", u, "", "", "skipped", ""] for u in self.skipped]
        rows += [["none", u, "", "", "kept", ""] for u in self.kept]
        for row in rows:
            w.writerow([csv_safe(c) for c in row])
        return buf.getvalue()


def csv_safe(cell: str) -> str:
    """Neutralise spreadsheet formulas: a cell starting with ``= + - @`` (or tab, CR) gets a ``'``."""
    return "'" + cell if cell[:1] in ("=", "+", "-", "@", "\t", "\r") else cell


def _md(text: str) -> str:
    """Escape what would break a Markdown table cell."""
    return text.replace("|", "\\|").replace("\n", " ")


def skipped_from(result: BomResult | None) -> list[str]:
    """Readable ``not uploaded`` lines from a BomResult: unmatched groups and skipped parts."""
    if result is None:
        return []
    out = [f"{', '.join(u.refs)} ({u.key or u.value or '?'}): {u.reason}" for u in result.unmatched]
    out += [f"{s.ref}: {s.reason}" for s in result.skipped]
    return out


def ignored_from(result: BomResult | None) -> list[str]:
    """Readable lines for the ignored parts: ``JP1: ignored by you (was unmatched, no ... field)``."""
    if result is None:
        return []
    return [f"{s.ref}: ignored by you" + (f" (was {s.was})" if s.was else "") for s in result.ignored]


_IN_KICAD = {
    "dnp": "marked DNP in KiCad",
    "excluded": "excluded from BOM in KiCad",
    "not_in_schematic": "not in the schematic in KiCad",
}


def included_from(result: BomResult | None) -> list[str]:
    """Readable lines for the parts included by hand: ``SH1: included manually though excluded ...``."""
    if result is None:
        return []
    return [f"{s.ref}: included manually though {_IN_KICAD[s.cause]}" for s in result.forced]


def apply(
    client: BomWriter,
    target_pk: int,
    diff: BomDiff,
    *,
    validate: bool = False,
    progress: Callable[[int, int, str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
    bom_result: BomResult | None = None,
    target_label: str = "",
) -> UploadReport:
    """Write the diff to the server: updates first, then creates, then deletes.

    That order means a failure part-way never leaves the BOM emptier than necessary. Each step's outcome (the
    server's message on failure) is recorded and the run continues after a failed line. ``cancel()`` is polled
    before every step; the remaining steps are then reported as not done. ``progress(done, total, text)`` is
    called after each step. A changed line sends only the fields that differ, so its note and flags survive.
    The BOM is validated only when ``validate`` is set, nothing failed and the run was not cancelled.
    """
    report = UploadReport(
        target=target_label,
        skipped=skipped_from(bom_result),
        kept=list(diff.kept),
        included=included_from(bom_result),
        ignored=ignored_from(bom_result),
    )
    report.unchanged = [e.label for e in diff.unchanged]
    plan: list[tuple[str, DiffEntry]] = (
        [("update", e) for e in diff.changed]
        + [("create", e) for e in diff.added]
        + [("delete", e) for e in diff.removed]
    )
    total = len(plan)
    for done, (action, entry) in enumerate(plan):
        qty = entry.quantity if action != "delete" else (entry.server.quantity if entry.server else 0.0)
        ref = entry.reference if action != "delete" else (entry.server.reference if entry.server else "")
        if report.cancelled or (cancel is not None and cancel()):
            report.cancelled = True
            report.steps.append(StepResult(action, entry.label, StepStatus.NOT_DONE, qty, ref))
            continue
        try:
            if action == "update":
                assert entry.server is not None
                fields: dict[str, Any] = {}
                if "quantity" in entry.changed_fields:
                    fields["quantity"] = entry.quantity
                if "reference" in entry.changed_fields:
                    fields["reference"] = entry.reference
                client.update_bom_item(entry.server.pk, **fields)
            elif action == "create":
                client.create_bom_item(target_pk, entry.sub_part, entry.quantity, entry.reference)
            else:
                assert entry.server is not None
                client.delete_bom_item(entry.server.pk)
            report.steps.append(StepResult(action, entry.label, StepStatus.OK, qty, ref))
        except Exception as e:  # noqa: BLE001 - whatever goes wrong in one step must not lose the report
            report.steps.append(StepResult(action, entry.label, StepStatus.FAILED, qty, ref, _readable(e)))
        if progress is not None:
            try:
                progress(done + 1, total, f"{action} {entry.label}")
            except Exception:  # noqa: BLE001 - a broken progress callback must not stop the upload
                log.warning("progress callback failed", exc_info=True)

    if validate and not report.cancelled and not report.failed:
        try:
            status = client.validate_bom(target_pk)
            report.validated = True
            if isinstance(status, dict) and status.get("pending"):
                report.validate_message = "validation is queued on the server"
        except Exception as e:  # noqa: BLE001 - the BOM is uploaded; only its validation failed
            report.validated = False
            report.validate_message = _readable(e)
    return report


def _readable(exc: Exception) -> str:
    """Message for the report: the text of our own errors, class and text for anything unexpected."""
    if isinstance(exc, InvenTreeError):
        return str(exc)
    log.warning("unexpected error while uploading: %r", exc, exc_info=True)
    return f"unexpected error ({exc.__class__.__name__}): {exc}"


class StaleBomError(Exception):
    """The target's BOM on the server is no longer what the user confirmed (someone else changed it)."""

    def __init__(self, fresh_bom: list[ServerBomItem], part: PartInfo) -> None:
        """Keep the BOM and part as the server has them now, so the window can show the new differences."""
        super().__init__("the InvenTree BOM changed since it was loaded")
        self.fresh_bom = fresh_bom
        self.part = part


class TargetBlockedError(Exception):
    """The target assembly cannot take a BOM any more (locked, deactivated, ...)."""

    def __init__(self, part: PartInfo) -> None:
        """Remember the part with its current state."""
        super().__init__(f"{part.label} is {part.blocked_reason}")
        self.part = part


class BomReader(Protocol):
    """The client methods :func:`recheck` needs."""

    def get_part(self, pk: int) -> PartInfo:
        """One part."""

    def get_bom(self, part_pk: int) -> list[ServerBomItem]:
        """Its BOM lines."""


def recheck(
    client: BomReader,
    target_pk: int,
    lines: list[BomLine],
    confirmed: BomDiff,
    *,
    compress: bool = False,
    keep_existing: bool = False,
) -> BomDiff:
    """Fetch the target and its BOM afresh and make sure the confirmed diff still describes them.

    Returns the new diff (equal in effect to ``confirmed``). Raises :class:`TargetBlockedError` when the
    target became locked / inactive meanwhile and :class:`StaleBomError` when the server's lines differ from
    those the user confirmed, before anything has been written.
    """
    part = client.get_part(target_pk)
    if part.blocked_reason:
        raise TargetBlockedError(part)
    fresh = client.get_bom(target_pk)
    now = diff_bom(fresh, lines, target_pk, compress=compress, keep_existing=keep_existing)
    if now.signature() != confirmed.signature():
        raise StaleBomError(fresh, part)
    return now
