# ruff: noqa: E501
"""Write a small but real KiCad 10 project (.kicad_pro + .kicad_pcb) for a live test of the plugin.

Usage: ``python tools/dev/make_demo_board.py [FOLDER]`` (default ``out/live_demo``). The board has 15 footprints
with a custom ``InvenTree`` property matching the local dev server's seed (dev/seed.py): part IDs (pk), IPNs, an
unknown IPN, one footprint without the property, one DNP and one excluded from the BOM. When the dev server and
``dev/.env.test`` are available the pks are looked up there; otherwise the pk examples fall back to "1".
Never prints the token. Python 3.11 compatible.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / "dev" / ".env.test"
NAME = "live_demo"


def _u() -> str:
    """A fresh UUID string for a KiCad object."""
    return str(uuid.uuid4())


def _q(s: str) -> str:
    """Quote a string for the S-expression file."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def lookup_pks() -> dict[str, str]:
    """Map IPN -> pk from the dev server (token from dev/.env.test); empty when it is not reachable."""
    try:
        env = dict(
            line.split("=", 1) for line in ENV_FILE.read_text(encoding="utf-8").splitlines() if "=" in line
        )
        r = requests.get(
            env["INVENTREE_TEST_URL"].rstrip("/") + "/api/part/",
            headers={"Authorization": f"Token {env['INVENTREE_TEST_TOKEN']}", "Accept": "application/json"},
            params={"limit": 500},
            timeout=5,
        )
        r.raise_for_status()
        data = r.json()
        rows = data["results"] if isinstance(data, dict) else data
        return {p["IPN"]: str(p["pk"]) for p in rows if p.get("IPN")}
    except Exception as exc:  # noqa: BLE001 - a missing server only means fallback ids
        print(f"note: dev server not used ({type(exc).__name__})", file=sys.stderr)
        return {}


def footprint(ref: str, value: str, lib: str, at: tuple[float, float], inv: str | None, *, connector: bool = False,
              attrs: str = "smd", net_a: str = "", net_b: str = "") -> str:
    """One footprint (two SMD pads, or four through-hole pins for the connector) with an optional InvenTree property."""
    props = (
        f'\t\t(property "Reference" {_q(ref)}\n\t\t\t(at 0 -1.5 0)\n\t\t\t(layer "F.SilkS")\n\t\t\t(uuid {_q(_u())})\n'
        f'\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1 1)\n\t\t\t\t\t(thickness 0.15)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n'
        f'\t\t(property "Value" {_q(value)}\n\t\t\t(at 0 1.5 0)\n\t\t\t(layer "F.Fab")\n\t\t\t(uuid {_q(_u())})\n'
        f'\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1 1)\n\t\t\t\t\t(thickness 0.15)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n'
        f'\t\t(property "Footprint" {_q(lib)}\n\t\t\t(at 0 0 0)\n\t\t\t(layer "F.Fab")\n\t\t\t(hide yes)\n'
        f'\t\t\t(uuid {_q(_u())})\n\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1 1)\n\t\t\t\t\t(thickness 0.15)\n'
        f'\t\t\t\t)\n\t\t\t)\n\t\t)\n'
    )
    if inv is not None:
        props += (
            f'\t\t(property "InvenTree" {_q(inv)}\n\t\t\t(at 0 0 0)\n\t\t\t(layer "F.Fab")\n\t\t\t(hide yes)\n'
            f'\t\t\t(uuid {_q(_u())})\n\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1 1)\n\t\t\t\t\t(thickness 0.15)\n'
            f'\t\t\t\t)\n\t\t\t)\n\t\t)\n'
        )
    pads = []
    if connector:
        for i in range(4):
            net = '(net 1 "GND")' if i == 0 else ""
            pads.append(
                f'\t\t(pad "{i + 1}" thru_hole circle\n\t\t\t(at {i * 2.54:.2f} 0)\n\t\t\t(size 1.7 1.7)\n'
                f'\t\t\t(drill 1)\n\t\t\t(layers "*.Cu" "*.Mask")\n\t\t\t(remove_unused_layers no)\n'
                f'\t\t\t{net}\n\t\t\t(uuid {_q(_u())})\n\t\t)'
            )
        attr_txt = "\t\t(attr through_hole)\n"
    else:
        for i, (dx, net) in enumerate(((-0.5, net_a), (0.5, net_b)), start=1):
            nettxt = f'(net {1 if net == "GND" else 2} {_q(net)})' if net else ""
            pads.append(
                f'\t\t(pad "{i}" smd roundrect\n\t\t\t(at {dx} 0)\n\t\t\t(size 0.6 0.6)\n'
                f'\t\t\t(layers "F.Cu" "F.Mask" "F.Paste")\n\t\t\t(roundrect_rratio 0.25)\n'
                f'\t\t\t{nettxt}\n\t\t\t(uuid {_q(_u())})\n\t\t)'
            )
        attr_txt = f"\t\t(attr {attrs})\n"
    return (
        f'\t(footprint {_q(lib)}\n\t\t(layer "F.Cu")\n\t\t(uuid {_q(_u())})\n\t\t(at {at[0]} {at[1]})\n'
        + props + attr_txt + "\n".join(pads) + "\n\t)"
    )


def board_text(pks: dict[str, str]) -> str:
    """The whole .kicad_pcb text: a 50 x 40 mm outline and the demo footprints."""

    def ipn(name: str, fallback: str) -> str:
        """The pk of a seeded IPN, or the fallback when the server was not queried."""
        return pks.get(name, fallback)

    # (ref, value, footprint lib, InvenTree property or None, extra attrs)
    rows = [
        ("R1", "10k", "Resistor_SMD:R_0603_1608Metric", "RES-10K-0603", "smd"),
        ("R2", "10k", "Resistor_SMD:R_0603_1608Metric", "RES-10K-0603", "smd"),
        ("R3", "1k", "Resistor_SMD:R_0603_1608Metric", ipn("RES-1K-0603", "2"), "smd"),   # a pk
        ("R4", "100R", "Resistor_SMD:R_0603_1608Metric", "RES-100R-0603", "smd"),
        ("R5", "4k7", "Resistor_SMD:R_0402_1005Metric", "RES-4K7-0402", "smd"),
        ("R6", "10k", "Resistor_SMD:R_0603_1608Metric", None, "smd"),                      # no property
        ("R7", "0R", "Resistor_SMD:R_0603_1608Metric", "RES-0R-0603", "smd dnp"),         # DNP
        ("C1", "100n", "Capacitor_SMD:C_0402_1005Metric", "CAP-100N-0402", "smd"),
        ("C2", "100n", "Capacitor_SMD:C_0402_1005Metric", ipn("CAP-100N-0402", "1"), "smd"),  # the same part by pk
        ("C3", "100n", "Capacitor_SMD:C_0603_1608Metric", "CAP-100N-0603", "smd"),
        ("C4", "10u", "Capacitor_SMD:C_0805_2012Metric", "CAP-10U-0805", "smd"),
        ("C5", "1u", "Capacitor_SMD:C_0603_1608Metric", "CAP-1U-0603", "smd"),
        ("C6", "22p", "Capacitor_SMD:C_0402_1005Metric", "CAP-22P-0402", "smd"),
        ("C7", "?", "Capacitor_SMD:C_0603_1608Metric", "CAP-DOES-NOT-EXIST", "smd"),     # unknown IPN
        ("TP1", "Testpoint", "TestPoint:TestPoint_Pad_D1.5mm", "RES-0R-0603", "smd exclude_from_bom"),  # excluded
    ]
    items = []
    for i, (ref, value, lib, inv, attrs) in enumerate(rows):
        at = (6.0 + 8.0 * (i % 5), 8.0 + 8.0 * (i // 5))
        items.append(footprint(ref, value, lib, at, inv, attrs=attrs, net_a="GND", net_b="VCC"))
    items.append(footprint("J1", "Conn_01x04", "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
                           (10.0, 34.0), "CON-HDR-1X4", connector=True, attrs="through_hole"))
    edge = "\n".join(
        f'\t(gr_line\n\t\t(start {a[0]} {a[1]})\n\t\t(end {b[0]} {b[1]})\n\t\t(stroke\n\t\t\t(width 0.05)\n'
        f'\t\t\t(type default)\n\t\t)\n\t\t(layer "Edge.Cuts")\n\t\t(uuid {_q(_u())})\n\t)'
        for a, b in [((0, 0), (50, 0)), ((50, 0), (50, 40)), ((50, 40), (0, 40)), ((0, 40), (0, 0))]
    )
    layers = (
        '\t\t(0 "F.Cu" signal)\n\t\t(2 "B.Cu" signal)\n\t\t(9 "F.Adhes" user "F.Adhesive")\n'
        '\t\t(11 "B.Adhes" user "B.Adhesive")\n\t\t(13 "F.Paste" user)\n\t\t(15 "B.Paste" user)\n'
        '\t\t(5 "F.SilkS" user "F.Silkscreen")\n\t\t(7 "B.SilkS" user "B.Silkscreen")\n'
        '\t\t(1 "F.Mask" user)\n\t\t(3 "B.Mask" user)\n\t\t(17 "Dwgs.User" user "User.Drawings")\n'
        '\t\t(19 "Cmts.User" user "User.Comments")\n\t\t(25 "Edge.Cuts" user)\n\t\t(27 "Margin" user)\n'
        '\t\t(31 "F.CrtYd" user "F.Courtyard")\n\t\t(29 "B.CrtYd" user "B.Courtyard")\n'
        '\t\t(35 "F.Fab" user)\n\t\t(33 "B.Fab" user)'
    )
    return (
        '(kicad_pcb\n\t(version 20260206)\n\t(generator "demo-board")\n\t(generator_version "10.0")\n'
        '\t(general\n\t\t(thickness 1.6)\n\t)\n\t(paper "A4")\n\t(layers\n' + layers + '\n\t)\n'
        '\t(setup\n\t\t(pad_to_mask_clearance 0)\n\t)\n'
        '\t(net 0 "")\n\t(net 1 "GND")\n\t(net 2 "VCC")\n' + edge + "\n" + "\n".join(items) + "\n)\n"
    )


def main() -> int:
    """Write the project folder."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", nargs="?", default=str(ROOT / "out" / "live_demo"))
    args = ap.parse_args()
    out = Path(args.folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{NAME}.kicad_pcb").write_text(board_text(lookup_pks()), encoding="utf-8", newline="\n")
    (out / f"{NAME}.kicad_pro").write_text(
        json.dumps({"meta": {"filename": f"{NAME}.kicad_pro", "version": 3}}, indent=2) + "\n", encoding="utf-8"
    )
    print(f"wrote {out / (NAME + '.kicad_pcb')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
