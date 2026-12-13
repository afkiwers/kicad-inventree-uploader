"""The window's colours, in a light and a dark variant that follow the system appearance.

Every colour the code used to hard-code lives here. Light values are the original ones (light mode looks as it
always did); dark values are darker, desaturated tints with light text. :func:`palette` picks the variant when
it is called (not at import), so a window built after the appearance is set gets the right colours. Text
colours are chosen for a contrast of at least 4.5:1 on their background (tests/test_ui_colours.py checks it).
No wx objects are created at import time.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Palette:
    """One variant's colours as ``#rrggbb`` strings (``rows``/``banners`` map a key to its tuple)."""

    dark: bool
    card: str  # the target-assembly card
    details_bg: str  # the details box under the table
    grey: str  # secondary text (captions, hints, status lines)
    grey_soft: str  # secondary text in the link dialog, search status and report
    grey_faint: str  # text of steps that were not done
    green: str
    red: str
    orange: str
    error_text: str  # search error line
    warn_button: str  # text of the primary button when it overwrites
    danger_button: str  # text of the confirmation's Overwrite button
    notice_bg: str  # warning box of the confirmation dialog
    notice_fg: str
    group_bg: str  # heading rows of the report
    report_ok: str
    report_failed: str
    report_skipped: str  # "not uploaded" lines
    rows: dict = field(default_factory=dict)  # RowStatus name -> (background, text)
    banners: dict = field(default_factory=dict)  # kind -> (background, border, text)


LIGHT = Palette(
    dark=False,
    card="#F3F5F8",
    details_bg="#FAFAFA",
    grey="#646464",
    grey_soft="#606060",
    grey_faint="#787878",
    green="#147828",
    red="#B02030",
    orange="#A86000",
    error_text="#A02030",
    warn_button="#963200",
    danger_button="#961414",
    notice_bg="#FFF1BD",
    notice_fg="#4D3B00",
    group_bg="#EEF0F3",
    report_ok="#146E28",
    report_failed="#AA1E28",
    report_skipped="#965A00",
    rows={
        "ADDED": ("#DDF2DE", "#1B1B1B"),
        "CHANGED": ("#FFF1BD", "#1B1B1B"),
        "REMOVED": ("#F9D6DA", "#1B1B1B"),
        "UNMATCHED": ("#ECECEC", "#A8202F"),
        "ERROR": ("#F9D6DA", "#A8202F"),
        "WARNING": ("#FFF8E1", "#1B1B1B"),
        "UNCHECKED": ("#F2F2F2", "#707070"),
        "SKIPPED": ("#F4F4F4", "#6E6E6E"),
        "IGNORED": ("#F4F4F4", "#6E6E6E"),
    },
    banners={
        "info": ("#E6F0FA", "#9CC3E8", "#14395E"),
        "warn": ("#FFF4CE", "#E5C25C", "#4D3B00"),
        "error": ("#FDE7E9", "#E8909A", "#6B0F1A"),
        "ok": ("#E3F5E1", "#8CCB88", "#14471A"),
    },
)

DARK = Palette(
    dark=True,
    card="#262A31",
    details_bg="#1D2025",
    grey="#A3ABB8",
    grey_soft="#A3ABB8",
    grey_faint="#9AA1AD",
    green="#6FD28A",
    red="#FF8B97",
    orange="#F0B060",
    error_text="#FF8B97",
    warn_button="#F0A060",
    danger_button="#FF9AA0",
    notice_bg="#4A3F12",
    notice_fg="#F5E7A8",
    group_bg="#2B2F36",
    report_ok="#6FD28A",
    report_failed="#FF8B97",
    report_skipped="#F0B060",
    rows={
        "ADDED": ("#1F3A28", "#E6EFE8"),
        "CHANGED": ("#4A3F12", "#F3ECD2"),
        "REMOVED": ("#4A2229", "#F5DDE0"),
        "UNMATCHED": ("#33363B", "#FF8F9B"),
        "ERROR": ("#4A2229", "#FF9AA5"),
        "WARNING": ("#3F3815", "#F3ECD2"),
        "UNCHECKED": ("#2C2F34", "#A9AFB9"),
        "SKIPPED": ("#25282D", "#9AA1AD"),
        "IGNORED": ("#25282D", "#9AA1AD"),
    },
    banners={
        "info": ("#16293D", "#3D6A99", "#CFE3F7"),
        "warn": ("#3D3410", "#8A7424", "#F5E6A8"),
        "error": ("#3F1A20", "#9C4A55", "#FFD0D5"),
        "ok": ("#16341A", "#3F7A45", "#CDECCD"),
    },
)


def system_is_dark() -> bool:
    """True when the system (or the app's forced) appearance is dark; False when wx cannot tell."""
    try:
        import wx

        return bool(wx.SystemSettings.GetAppearance().IsDark())
    except Exception:  # noqa: BLE001 - old wx or no app: light
        return False


def palette() -> Palette:
    """The palette of the current appearance."""
    return DARK if system_is_dark() else LIGHT


def colour(hex_: str):
    """A ``#rrggbb`` string as a ``wx.Colour``."""
    import wx

    return wx.Colour(hex_)


def luminance(hex_: str) -> float:
    """Relative luminance of a ``#rrggbb`` colour (WCAG 2)."""
    h = hex_.lstrip("#")
    out = []
    for i in (0, 2, 4):
        c = int(h[i : i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two ``#rrggbb`` colours (1..21)."""
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)
