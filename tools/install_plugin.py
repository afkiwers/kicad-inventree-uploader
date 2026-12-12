"""Copy the plugin and the ``inventree_bom`` package into KiCad's plugin folder.

Target: ``<Documents>/KiCad/10.0/plugins/inventree-bom/`` (Windows: the Documents known folder, which may be
redirected to OneDrive; macOS: ~/Documents; Linux: ~/.local/share/kicad/10.0/plugins).
Usage: python tools/install_plugin.py [--dry-run] [--uninstall]
"""

from __future__ import annotations

import argparse
import ctypes
import shutil
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR_NAME = "inventree-bom"
KICAD_VERSION = "10.0"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info")


def windows_documents() -> Path:
    """Return the Documents folder via SHGetKnownFolderPath(FOLDERID_Documents) (follows redirection)."""

    class GUID(ctypes.Structure):
        """Win32 GUID layout."""

        _fields_ = [
            ("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8),
        ]

    guid_str = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"  # FOLDERID_Documents
    u = uuid.UUID(guid_str)
    guid = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    out = ctypes.c_wchar_p()
    fn = ctypes.windll.shell32.SHGetKnownFolderPath  # type: ignore[attr-defined]
    fn.argtypes = [ctypes.POINTER(GUID), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    if fn(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0 or not out.value:
        raise RuntimeError("SHGetKnownFolderPath(FOLDERID_Documents) failed")
    path = Path(out.value)
    ctypes.windll.ole32.CoTaskMemFree(out)  # type: ignore[attr-defined]
    return path


def plugins_root() -> Path:
    """Return KiCad's user plugin folder for this OS."""
    if sys.platform == "win32":
        return windows_documents() / "KiCad" / KICAD_VERSION / "plugins"
    if sys.platform == "darwin":
        return Path.home() / "Documents" / "KiCad" / KICAD_VERSION / "plugins"
    return Path.home() / ".local" / "share" / "kicad" / KICAD_VERSION / "plugins"


def main(argv: list[str] | None = None) -> int:
    """Install, dry-run or uninstall the plugin; returns the exit code."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="print what would be done, change nothing")
    ap.add_argument("--uninstall", action="store_true", help="remove the installed copy")
    args = ap.parse_args(argv)

    target = plugins_root() / PLUGIN_DIR_NAME
    if args.uninstall:
        print(f"remove {target}")
        if not args.dry_run and target.exists():
            shutil.rmtree(target)
        return 0

    print(f"install into {target}")
    print(f"  copy {ROOT / 'plugin'}/*  ->  {target}/")
    print(f"  copy {ROOT / 'src' / 'inventree_bom'}  ->  {target / 'inventree_bom'}")
    if args.dry_run:
        return 0
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(ROOT / "plugin", target, ignore=IGNORE)
    shutil.copytree(ROOT / "src" / "inventree_bom", target / "inventree_bom", ignore=IGNORE)
    print("done; restart KiCad's PCB editor (or Tools > External Plugins > Refresh)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
