"""Read the open board through KiCad's IPC API. The only module that imports ``kipy``."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, TypeVar

from .models import BoardPart

T = TypeVar("T")

MIN_KICAD_MAJOR = 10
# How long the API client waits for KiCad's reply (kicad-python's default is 2 s).
API_TIMEOUT_MS = 30_000
# How long a request is retried while KiCad answers "busy" (a modal dialog, an active tool, zone filling).
BUSY_WAIT_S = 20.0


class KiCadConnectionError(RuntimeError):
    """KiCad's API cannot be reached (kipy missing, API off, KiCad too old); the text says what to do."""


class KiCadBusyError(RuntimeError):
    """KiCad kept refusing requests (busy) for the whole waiting time."""


def when_ready(fn: Callable[..., T], *args: Any, wait: float = BUSY_WAIT_S, **kwargs: Any) -> T:
    """Call ``fn``, retrying (backoff 0.2 s up to 1 s) while KiCad answers AS_BUSY, for up to ``wait`` s.

    KiCad refuses every request while a modal dialog is open or an interactive tool is active. ``fn`` must be
    safe to repeat (reads are). Other API errors propagate unchanged.
    """
    from kipy.errors import ApiError
    from kipy.proto.common import ApiStatusCode

    start = time.monotonic()
    delay = 0.2
    while True:
        try:
            return fn(*args, **kwargs)
        except ApiError as e:
            if e.code != ApiStatusCode.AS_BUSY:
                raise
            if time.monotonic() - start >= wait:
                raise KiCadBusyError(
                    "KiCad is busy and does not accept requests: close any open dialog in the PCB editor, "
                    "finish the active tool (Esc) and wait for running operations, then try again."
                ) from e
            time.sleep(delay)
            delay = min(2 * delay, 1.0)


def connect() -> Any:
    """Connect to the running KiCad (KiCad passes the socket and token in the environment of a plugin)."""
    try:
        from kipy import KiCad
    except ImportError as e:
        raise KiCadConnectionError("kicad-python (kipy) is not installed in this Python environment") from e
    try:
        kicad = KiCad(client_name="inventree-bom", timeout_ms=API_TIMEOUT_MS)
        version = kicad.get_version()
    except Exception as e:  # kipy raises several connection error types
        raise KiCadConnectionError(
            "cannot reach KiCad's API server. Enable it in KiCad: Preferences > Plugins > Enable KiCad API, "
            f"and make sure the PCB editor is open. ({e})"
        ) from e
    if version.major < MIN_KICAD_MAJOR:
        raise KiCadConnectionError(
            f"KiCad {version.major}.{version.minor} found; this plugin needs KiCad {MIN_KICAD_MAJOR} or newer"
        )
    return kicad


def _lib_id(lib_id: Any) -> str:
    """Format a kipy LibraryIdentifier as ``library:name`` (just the name when there is no library)."""
    library, name = getattr(lib_id, "library", "") or "", getattr(lib_id, "name", "") or ""
    return f"{library}:{name}" if library and name else name


def parts_from_footprints(footprints: Iterable[Any], field_type: type | None = None) -> list[BoardPart]:
    """Map kipy ``FootprintInstance`` objects (or look-alikes) to :class:`BoardPart`.

    ``fields`` are the definition's custom ``Field`` items; reference and value come from their own fields.
    ``field_type`` is the class that marks a field item (kipy's ``Field``); it is looked up when omitted.
    """
    if field_type is None:
        from kipy.board_types import Field as field_type  # noqa: N813
    parts = []
    for fp in footprints:
        attrs = fp.attributes
        fields = {
            item.name: item.text.value
            for item in fp.definition.items
            if isinstance(item, field_type) and item.name
        }
        parts.append(
            BoardPart(
                ref=fp.reference_field.text.value,
                value=fp.value_field.text.value,
                footprint=_lib_id(fp.definition.id),
                fields=fields,
                dnp=bool(attrs.do_not_populate),
                exclude_from_bom=bool(attrs.exclude_from_bill_of_materials),
                in_schematic=not attrs.not_in_schematic,
            )
        )
    return parts


def board_path(board: Any) -> str | None:
    """Path of the board file (project folder + file name) when KiCad reports both, else None."""
    try:
        doc = board.document
        filename = doc.board_filename
        folder = doc.project.path
    except Exception:
        return None
    if not filename:
        return None
    return str(Path(folder) / filename) if folder else filename


def read_board(kicad: Any) -> tuple[str | None, list[BoardPart]]:
    """Read the open board: ``(board file path or None, parts)``. Retries while KiCad is busy."""
    board = when_ready(kicad.get_board)
    footprints = when_ready(board.get_footprints)
    return board_path(board), parts_from_footprints(footprints)
