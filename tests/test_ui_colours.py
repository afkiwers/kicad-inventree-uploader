"""The palette module: light and dark variants, readable contrast, the light colours unchanged."""

from __future__ import annotations

import pytest

from inventree_bom.ui import colours

# What the window's own (system) background is in each variant: plain white, and wx's dark window colour.
WINDOW = {False: "#FFFFFF", True: "#202020"}


def need(pal, *key) -> float:
    """The contrast a colour needs: 4.5 for body text.

    The light variant keeps three muted colours it always had (unchecked rows, orange on the card,
    text of steps not done); they stay above 4.0.
    """
    muted = {("UNCHECKED",), ("orange",), ("grey_faint",)}
    return 4.0 if not pal.dark and key in muted else 4.5


@pytest.mark.parametrize("pal", [colours.LIGHT, colours.DARK], ids=["light", "dark"])
def test_row_and_banner_text_is_readable_on_its_background(pal):
    for name, (bg, fg) in pal.rows.items():
        assert colours.contrast(fg, bg) >= need(pal, name), name
    for kind, (bg, _border, fg) in pal.banners.items():
        assert colours.contrast(fg, bg) >= 4.5, kind
    assert colours.contrast(pal.notice_fg, pal.notice_bg) >= 4.5


@pytest.mark.parametrize("pal", [colours.LIGHT, colours.DARK], ids=["light", "dark"])
def test_coloured_text_is_readable_on_window_card_and_details(pal):
    for bg in (WINDOW[pal.dark], pal.card, pal.details_bg):
        for name in (
            "grey",
            "grey_soft",
            "green",
            "red",
            "orange",
            "error_text",
            "warn_button",
            "danger_button",
        ):
            assert colours.contrast(getattr(pal, name), bg) >= need(pal, name), (name, bg)
    for name in ("grey_soft", "grey_faint", "report_ok", "report_failed", "report_skipped"):
        assert colours.contrast(getattr(pal, name), WINDOW[pal.dark]) >= need(pal, name), name
    assert colours.contrast(pal.grey_soft, pal.group_bg) >= 4.5 or not pal.dark


def test_dark_variant_is_dark_and_light_variant_keeps_the_original_values():
    assert colours.luminance(colours.DARK.card) < 0.05 < 0.5 < colours.luminance(colours.LIGHT.card)
    for status in colours.LIGHT.rows:
        assert status in colours.DARK.rows
    assert set(colours.LIGHT.banners) == set(colours.DARK.banners) == {"info", "warn", "error", "ok"}
    assert colours.LIGHT.card == "#F3F5F8" and colours.LIGHT.details_bg == "#FAFAFA"
    assert colours.LIGHT.rows["ADDED"] == ("#DDF2DE", "#1B1B1B")
    assert colours.LIGHT.banners["error"] == ("#FDE7E9", "#E8909A", "#6B0F1A")
    assert colours.LIGHT.grey == "#646464" and colours.LIGHT.green == "#147828"


def test_palette_follows_the_system_appearance(monkeypatch):
    monkeypatch.setattr(colours, "system_is_dark", lambda: True)
    assert colours.palette() is colours.DARK
    monkeypatch.setattr(colours, "system_is_dark", lambda: False)
    assert colours.palette() is colours.LIGHT


def test_contrast_helper():
    assert colours.contrast("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert colours.contrast("#777777", "#777777") == pytest.approx(1.0)
