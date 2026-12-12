"""Generate the plugin's toolbar icons (BOM list glyph with an up-arrow), light and dark, 24 and 48 px.

Needs Pillow (dev dependency). Drawn at 8x and downsampled for clean edges.
Usage: python tools/make_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / "plugin" / "icons"
SCALE = 8
# Stroke colours: dark glyph for light themes, light glyph for dark themes; accent for the arrow.
THEMES = {
    "light": ((45, 55, 72, 255), (0, 120, 212, 255)),
    "dark": ((226, 232, 240, 255), (96, 175, 255, 255)),
}


def draw_icon(size: int, ink: tuple, accent: tuple) -> Image.Image:
    """Return a ``size`` x ``size`` RGBA icon: a sheet with three list rows and an up-arrow over it."""
    s = size * SCALE
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = s / 24.0  # drawing unit: the icon is laid out on a 24 x 24 grid
    w = max(1, round(1.6 * u))

    # Sheet outline (rounded rectangle).
    d.rounded_rectangle([3 * u, 2 * u, 18 * u, 21 * u], radius=2 * u, outline=ink, width=w)
    # BOM rows: bullet + line.
    for y in (7, 11.5, 16):
        d.ellipse([5.5 * u, (y - 0.9) * u, 7.3 * u, (y + 0.9) * u], fill=ink)
        d.line([9 * u, y * u, 15.5 * u, y * u], fill=ink, width=w)
    # Up-arrow badge at the lower right.
    d.ellipse([12.5 * u, 12.5 * u, 23.5 * u, 23.5 * u], fill=accent)
    white = (255, 255, 255, 255)
    cx = 18 * u
    d.line([cx, 20.5 * u, cx, 15.5 * u], fill=white, width=w)
    d.polygon([(cx, 14.2 * u), (cx - 2.4 * u, 17 * u), (cx + 2.4 * u, 17 * u)], fill=white)
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    """Write plugin/icons/upload-bom-<theme>-<size>.png for both themes and sizes."""
    OUT.mkdir(parents=True, exist_ok=True)
    for theme, (ink, accent) in THEMES.items():
        for size in (24, 48):
            path = OUT / f"upload-bom-{theme}-{size}.png"
            draw_icon(size, ink, accent).save(path)
            print("wrote", path)


if __name__ == "__main__":
    main()
