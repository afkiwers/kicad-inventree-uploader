"""Generate the plugin's toolbar icons (teal hexagon, BOM list rows, orange upload arrow), light and dark.

Sizes 16, 24, 32 and 48 px (24 and 48: the toolbar; 16 and 32: the title bar and taskbar).
Needs Pillow (dev dependency). Drawn at 8x and downsampled for clean edges.
Usage: python tools/make_icons.py
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / "plugin" / "icons"
SCALE = 8
# Hexagon (fill, rim) per theme: dark rim on light toolbars, light rim on dark ones.
THEMES = {
    "light": ((20, 112, 130, 255), (10, 60, 72, 255)),
    "dark": ((38, 150, 168, 255), (205, 235, 240, 255)),
}
ORANGE = (244, 140, 40, 255)
WHITE = (255, 255, 255, 255)


def hex_points(cx: float, cy: float, r: float) -> list[tuple[float, float]]:
    """Return the six vertices of a flat-top hexagon (y grows downward), starting at the right-hand vertex."""
    angles = [math.radians(60 * k) for k in range(6)]
    return [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in angles]


def draw_icon(size: int, fill: tuple, rim: tuple) -> Image.Image:
    """Return a ``size`` x ``size`` RGBA icon: a flat-top hexagon with BOM rows and an orange upload badge."""
    s = size * SCALE
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = s / 24.0  # drawing unit: the icon is laid out on a 24 x 24 grid

    def sc(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        """Scale grid points to pixels."""
        return [(x * u, y * u) for x, y in pts]

    # Hexagon: filled teal with a rim; a flat-top shape, so it reads differently from a pointy-top frame.
    cx, cy = 11.5, 11.5
    pts = sc(hex_points(cx, cy, 11.0))
    d.polygon(pts, fill=fill)
    d.polygon(pts, outline=rim, width=max(1, round(1.0 * u)))
    # BOM list: three rows of bullet + line, white.
    w = max(1, round(1.7 * u))
    for y in (6.9, 10.4, 13.9):
        d.ellipse([4.6 * u, (y - 1.0) * u, 6.6 * u, (y + 1.0) * u], fill=WHITE)
        d.line([8.4 * u, y * u, 16.0 * u, y * u], fill=WHITE, width=w)
    # Upload badge at the lower right: orange disc with a thin white ring and a thick white up-arrow.
    bx, by, br = 17.8, 17.8, 5.7
    rr = br + 0.7
    d.ellipse([(bx - rr) * u, (by - rr) * u, (bx + rr) * u, (by + rr) * u], fill=WHITE)
    d.ellipse([(bx - br) * u, (by - br) * u, (bx + br) * u, (by + br) * u], fill=ORANGE)
    d.line([bx * u, (by + 2.6) * u, bx * u, (by - 0.4) * u], fill=WHITE, width=max(1, round(2.0 * u)))
    d.polygon(sc([(bx, by - 3.5), (bx - 2.9, by - 0.2), (bx + 2.9, by - 0.2)]), fill=WHITE)
    return img.resize((size, size), Image.LANCZOS)


def package_icon(size: int = 64) -> Image.Image:
    """Return the Plugin and Content Manager package icon (the light design, 64 px by default)."""
    fill, rim = THEMES["light"]
    return draw_icon(size, fill, rim)


def main() -> None:
    """Write plugin/icons/upload-bom-<theme>-<size>.png for both themes and sizes."""
    OUT.mkdir(parents=True, exist_ok=True)
    for theme, (fill, rim) in THEMES.items():
        for size in (16, 24, 32, 48):
            path = OUT / f"upload-bom-{theme}-{size}.png"
            draw_icon(size, fill, rim).save(path)
            print("wrote", path)


if __name__ == "__main__":
    main()
