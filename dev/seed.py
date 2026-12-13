"""Seed the local development InvenTree server (dev/docker-compose.yml) with test data.

Idempotent: every object is looked up (parts by IPN and revision, categories by name and parent) before it is
created, so a second run creates nothing. Writes the admin's API token to ``dev/.env.test`` (gitignored) and
never prints it. Needs only ``requests``; Python 3.11 compatible.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import requests

DEV_DIR = Path(__file__).resolve().parent
ENV_FILE = DEV_DIR / ".env.test"

# Throwaway credentials of the dev compose file (a localhost-only server, never real).
DEFAULT_URL = "http://localhost:8090"
ADMIN_USER = "admin"
ADMIN_PASSWORD = "inventree-dev-only"

# Category tree: top level "Electronics" with these subcategories.
SUBCATEGORIES = ["Resistors", "Capacitors", "ICs", "Connectors", "Diodes", "Inductors", "Mechanical"]

# (IPN, name, description, subcategory, active)
COMPONENTS = [
    ("RES-10K-0603", "Resistor 10k 0603", "10 kOhm 1% 0603", "Resistors", True),
    ("RES-1K-0603", "Resistor 1k 0603", "1 kOhm 1% 0603", "Resistors", True),
    ("RES-100R-0603", "Resistor 100R 0603", "100 Ohm 1% 0603", "Resistors", True),
    ("RES-4K7-0402", "Resistor 4.7k 0402", "4.7 kOhm 1% 0402", "Resistors", True),
    ("RES-0R-0603", "Resistor 0R 0603", "Zero ohm link 0603", "Resistors", True),
    ("CAP-100N-0402", "Capacitor 100nF 0402", "100 nF 16 V X7R 0402", "Capacitors", True),
    ("CAP-100N-0603", "Capacitor 100nF 0603", "100 nF 50 V X7R 0603", "Capacitors", True),
    ("CAP-10U-0805", "Capacitor 10uF 0805", "10 uF 25 V X5R 0805", "Capacitors", True),
    ("CAP-1U-0603", "Capacitor 1uF 0603", "1 uF 16 V X7R 0603", "Capacitors", True),
    ("CAP-22P-0402", "Capacitor 22pF 0402", "22 pF 50 V C0G 0402", "Capacitors", True),
    ("IC-STM32G0", "STM32G0B1 MCU", "Arm Cortex-M0+ MCU LQFP-48", "ICs", True),
    ("IC-LDO-3V3", "LDO 3.3 V", "3.3 V 500 mA LDO SOT-23-5", "ICs", True),
    ("IC-OPA-TLV", "Op-amp TLV6001", "Rail-to-rail op-amp SOT-23-5", "ICs", True),
    ("CON-USB-C", "USB-C receptacle", "USB Type-C 2.0 receptacle", "Connectors", True),
    ("CON-HDR-1X4", "Header 1x4", "2.54 mm pin header 1x4", "Connectors", True),
    ("CON-JST-PH2", "JST PH 2-pin", "JST PH 2-pin header, vertical", "Connectors", True),
    ("DIO-SCHOTTKY-SOD123", "Schottky diode", "40 V 1 A Schottky SOD-123", "Diodes", True),
    ("LED-GRN-0603", "LED green 0603", "Green LED 0603", "Diodes", True),
    ("IND-10U-1008", "Inductor 10uH", "10 uH 1 A shielded 1008", "Inductors", True),
    ("MECH-STANDOFF-M3", "Standoff M3", "M3 x 10 mm brass standoff", "Mechanical", True),
    ("RES-OBSOLETE-0805", "Resistor 10k 0805 (obsolete)", "Inactive part for tests", "Resistors", False),
]

# (name, revision, IPN, description)
ASSEMBLIES = [
    ("PCBA Demo Board", "A", "PCBA-DEMO", "Demo board, revision A"),
    ("PCBA Demo Board", "B", "PCBA-DEMO", "Demo board, revision B"),
    ("PCBA Sensor Board", "", "PCBA-SENSOR", "Sensor board"),
]

# BOM of "PCBA Demo Board" rev A: (component IPN, quantity, reference designators, note)
DEMO_A_BOM = [
    ("RES-10K-0603", 4, "R1, R2, R3, R4", ""),
    ("CAP-100N-0402", 6, "C1, C2, C3, C4, C5, C6", "Place close to the MCU supply pins"),
    ("CAP-10U-0805", 2, "C7, C8", ""),
    ("IC-STM32G0", 1, "U1", ""),
    ("IC-LDO-3V3", 1, "U2", ""),
    ("CON-USB-C", 1, "J1", ""),
]


class Client:
    """Minimal InvenTree REST client (token authenticated) with get-or-create helpers."""

    def __init__(self, base: str, token: str) -> None:
        """Remember the server URL and set the token header for every request."""
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Token {token}"
        self.s.headers["Accept"] = "application/json"

    def get(self, path: str, **params):
        """GET ``path`` and return the decoded JSON (list endpoints may be a list or a paged dict)."""
        r = self.s.get(f"{self.base}{path}", params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        return data["results"] if isinstance(data, dict) and "results" in data else data

    def post(self, path: str, payload: dict) -> dict:
        """POST ``payload`` as JSON; raise with the server's message on failure."""
        r = self.s.post(f"{self.base}{path}", json=payload, timeout=30)
        if not r.ok:
            raise RuntimeError(f"POST {path} -> {r.status_code}: {r.text[:300]}")
        return r.json()


def wait_for_server(base: str, timeout: float = 300.0) -> None:
    """Poll ``/api/`` until the server answers or ``timeout`` seconds pass."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            if requests.get(f"{base}/api/", timeout=5).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(3)
    raise SystemExit(f"server at {base} did not come up within {timeout:.0f} s")


def fetch_token(base: str) -> str:
    """Return a working admin API token: the one in dev/.env.test if it still works, else a new one.

    The server refuses a second token with the same name, so a re-run reuses the stored token; when that is
    rejected (server reset) a new token is requested under a fresh name.
    """
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.startswith("INVENTREE_TEST_TOKEN="):
                old = line.split("=", 1)[1].strip()
                hdr = {"Authorization": f"Token {old}"}
                r = requests.get(f"{base}/api/user/me/", headers=hdr, timeout=30)
                if r.ok:
                    return old
    r = requests.get(
        f"{base}/api/user/token/",
        params={"name": f"inventree-bom-dev-{int(time.time())}"},
        auth=(ADMIN_USER, ADMIN_PASSWORD),
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["token"]


def write_env(base: str, token: str) -> None:
    """Write the URL and token to dev/.env.test (the only place the token lives)."""
    ENV_FILE.write_text(f"INVENTREE_TEST_URL={base}\nINVENTREE_TEST_TOKEN={token}\n", encoding="utf-8")


def ensure_category(c: Client, name: str, parent: int | None, stats: dict) -> int:
    """Return the pk of category ``name`` under ``parent``, creating it when missing."""
    for cat in c.get("/api/part/category/", search=name):
        if cat["name"] == name and cat.get("parent") == parent:
            stats["existing"] += 1
            return cat["pk"]
    payload = {"name": name, "description": f"{name} (dev seed)"}
    if parent is not None:
        payload["parent"] = parent
    stats["created"] += 1
    return c.post("/api/part/category/", payload)["pk"]


def ensure_part(c: Client, ipn: str, revision: str, payload: dict, stats: dict, report: list) -> int:
    """Return the pk of the part with ``ipn`` and ``revision``, creating it when missing."""
    for p in c.get("/api/part/", IPN=ipn, active="", limit=100):
        if p["IPN"] == ipn and (p.get("revision") or "") == revision:
            stats["existing"] += 1
            report.append(("existing", p["pk"], ipn, revision))
            return p["pk"]
    pk = c.post("/api/part/", payload)["pk"]
    stats["created"] += 1
    report.append(("created", pk, ipn, revision))
    return pk


def main(argv: list[str] | None = None) -> int:
    """Seed categories, parts and the demo BOM; write the token file; print a summary."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default=DEFAULT_URL)
    args = ap.parse_args(argv)
    base = args.url.rstrip("/")

    wait_for_server(base)
    token = fetch_token(base)
    write_env(base, token)
    print("token written")
    c = Client(base, token)

    stats = {"created": 0, "existing": 0}
    report: list = []
    root = ensure_category(c, "Electronics", None, stats)
    subs = {n: ensure_category(c, n, root, stats) for n in SUBCATEGORIES}
    print(f"categories: created {stats['created']}, existing {stats['existing']}")

    pstats = {"created": 0, "existing": 0}
    pk_by_ipn: dict[str, int] = {}
    for ipn, name, desc, sub, active in COMPONENTS:
        pk_by_ipn[ipn] = ensure_part(
            c, ipn, "",
            {"name": name, "IPN": ipn, "description": desc, "category": subs[sub], "component": True,
             "assembly": False, "active": active},
            pstats, report,
        )
    asm_pk: dict[tuple[str, str], int] = {}
    for name, rev, ipn, desc in ASSEMBLIES:
        payload = {"name": name, "IPN": ipn, "description": desc, "category": root, "component": False,
                   "assembly": True, "active": True}
        if rev:
            payload["revision"] = rev
        if rev == "B":  # a revision refers to the first revision of the same part
            payload["revision_of"] = asm_pk[(name, "A")]
        asm_pk[(name, rev)] = ensure_part(c, ipn, rev, payload, pstats, report)

    # Existing BOM for "PCBA Demo Board" rev A (skip lines whose sub part is already there).
    demo_a = asm_pk[("PCBA Demo Board", "A")]
    have = {b["sub_part"] for b in c.get("/api/bom/", part=demo_a, limit=200)}
    bom_new = 0
    for ipn, qty, ref, note in DEMO_A_BOM:
        if pk_by_ipn[ipn] in have:
            continue
        line = {"part": demo_a, "sub_part": pk_by_ipn[ipn], "quantity": qty, "reference": ref}
        if note:
            line["note"] = note
        c.post("/api/bom/", line)
        bom_new += 1

    print(f"parts: created {pstats['created']}, existing {pstats['existing']}; new BOM lines: {bom_new}")
    for state, pk, ipn, rev in report:
        print(f"  {state:8} pk={pk:<4} {ipn}{' rev ' + rev if rev else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
