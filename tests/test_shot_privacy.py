"""tools/dev/shot_privacy.py: a screen grab is refused when a foreign window is in it (no desktop needed)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "dev"))
import shot_privacy as sp  # noqa: E402

ME = 4242


def test_all_own_windows_pass() -> None:
    """Every sample belonging to this process is accepted."""
    n = sp.verify_private((100, 100, 400, 300), lambda x, y: ME, own_pid=ME)
    assert n > 10


def test_foreign_window_aborts_with_a_message() -> None:
    """One foreign pixel area inside the rectangle aborts the shot."""

    def pid_at(x: int, y: int) -> int:
        """A browser window covers the lower right corner."""
        return 999 if x >= 350 and y >= 250 else ME

    with pytest.raises(sp.PrivacyError, match="another program"):
        sp.verify_private((100, 100, 400, 300), pid_at, own_pid=ME)


def test_no_window_at_all_aborts() -> None:
    """A point with no window (None) is not ours either."""
    with pytest.raises(sp.PrivacyError):
        sp.verify_private((0, 0, 50, 50), lambda x, y: None, own_pid=ME)


def test_samples_include_last_row_and_column() -> None:
    """The far edge is sampled even when the step does not divide the size."""
    pts = sp.sample_points((0, 0, 45, 45), 20)
    assert (44, 44) in pts and (0, 0) in pts and (40, 0) in pts


def test_crop_is_window_plus_own_popups_clipped_to_the_backdrop() -> None:
    """The crop is the smallest rectangle holding the window and its popups, never beyond the backdrop."""
    main = (10, 10, 110, 110)
    extent = (10, 10, 210, 150)
    popup = (90, 60, 160, 200)  # reaches below the backdrop: clipped
    far = (500, 500, 600, 600)  # outside: ignored
    assert sp.crop_rect(main, [popup, far], extent) == (10, 10, 160, 150)
    assert sp.crop_rect(main, [], extent) == main
