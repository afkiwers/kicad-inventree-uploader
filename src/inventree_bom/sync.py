"""Apply a :class:`~inventree_bom.diff.BomDiff` to the server and report what happened."""

from __future__ import annotations

import csv
import enum
import io
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .diff import BomDiff, DiffEntry
from .inventree_api import InvenTreeError
from .models import BomResult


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
        if self.unchanged:
            lines += ["## Unchanged", ""] + [f"- {_md(u)}" for u in self.unchanged] + [""]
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
        rows += [["none", u, "", "", "skipped", ""] for u in self.skipped]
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
    report = UploadReport(target=target_label, skipped=skipped_from(bom_result))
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
        except InvenTreeError as e:
            report.steps.append(StepResult(action, entry.label, StepStatus.FAILED, qty, ref, str(e)))
        if progress is not None:
            progress(done + 1, total, f"{action} {entry.label}")

    if validate and not report.cancelled and not report.failed:
        try:
            status = client.validate_bom(target_pk)
            report.validated = True
            if isinstance(status, dict) and status.get("pending"):
                report.validate_message = "validation is queued on the server"
        except InvenTreeError as e:
            report.validated = False
            report.validate_message = str(e)
    return report
