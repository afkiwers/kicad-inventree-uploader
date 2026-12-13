"""Build a KiCad Plugin and Content Manager package: a zip for Plugin and Content Manager > Install from File.

    python tools/make_pcm_package.py                    # out/dist/inventree-bom-<version>-pcm.zip, from HEAD
    python tools/make_pcm_package.py --working-tree     # the files on disk instead of the last commit
    python tools/make_pcm_package.py --version 0.1.0    # the version to give it (a release: its tag, v dropped)
    python tools/make_pcm_package.py --tag v0.1.0       # like above, but refuses a tag that differs from pyproject.toml
    python tools/make_pcm_package.py --status testing --out DIR

Layout (dev-docs.kicad.org/en/addons): metadata.json at the root, the plugin directly in plugins/ (plugin.json, the
entry script, icons, requirements.txt and the ``inventree_bom`` package with its html pages), the 64 px package
icon in resources/icon.png. That is the folder tools/install_plugin.py copies, so KiCad sees the same plugin
either way. The version entry says runtime "ipc" (an IPC API plugin, KiCad 9.0.1+) and kicad_version 10.0. KiCad
installs it to <Documents>/KiCad/10.0/3rdparty/plugins/io_github_afkiwers_inventree-bom and builds the plugin's
Python environment from requirements.txt on the next start.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

IDENTIFIER = "io.github.afkiwers.inventree-bom"
NAME = "InvenTree BOM Uploader"
SLUG = "inventree-bom"
REPO = "https://github.com/afkiwers/kicad-inventree-uploader"
DESCRIPTION = "Uploads the board's bill of materials to an InvenTree server, after a diff you confirm."
DESCRIPTION_FULL = """Uploads the open board's bill of materials to an assembly part in an InvenTree server.

- Reads the footprints over KiCad's IPC API and matches each one to an InvenTree part through a footprint field.
- Shows the differences against the BOM already on the server, line by line, and writes only after you confirm.
- Nothing is ever written to the board.

Needs the KiCad API (Preferences > Plugins > Enable KiCad API). After installing, KiCad builds the plugin's own \
Python environment (kicad-python, wxPython, requests, keyring): this needs internet access, so restart KiCad and \
wait a few minutes until the toolbar button "Upload BOM to InvenTree" appears in the PCB editor."""
# The PCM schema's limits (go.kicad.org/pcm/schemas/v1); KiCad's guidelines ask for a short description (<= 150)
DESCRIPTION_MAX, DESCRIPTION_FULL_MAX = 150, 5000
VERSION_PATTERN = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,6}")   # the schema's version pattern
SKIP = ("__pycache__", ".pyc", ".egg-info", ".lck")            # never packed
SOURCES = ("plugin", "src/inventree_bom")                      # what goes into plugins/


def git(*args: str) -> bytes:
    """Run git in the repo and return its output (raises when git fails)."""
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def package_dest(path: str) -> str:
    """Map a repository path to its place in the package: plugin/x -> plugins/x, src/inventree_bom/x ->
    plugins/inventree_bom/x."""
    if path.startswith("plugin/"):
        return "plugins/" + path[len("plugin/"):]
    return "plugins/" + path[len("src/"):]


def skipped(rel: str) -> bool:
    """True for files that are never packed (caches and lock files)."""
    return any(s in rel for s in SKIP)


def committed_files() -> dict[str, bytes]:
    """The plugin files as in the last commit (git archive), keyed by their path in the package."""
    tar = tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", "HEAD", *SOURCES)))
    return {package_dest(m.name): tar.extractfile(m).read()
            for m in tar.getmembers() if m.isfile() and not skipped(m.name)}


def working_files() -> dict[str, bytes]:
    """The plugin files as they are on disk (caches left out), keyed by their path in the package."""
    out = {}
    for base in SOURCES:
        for p in sorted((ROOT / base).rglob("*")):
            rel = p.relative_to(ROOT).as_posix()
            if p.is_file() and not skipped(rel):
                out[package_dest(rel)] = p.read_bytes()
    return out


def pyproject_version() -> str:
    """The version in pyproject.toml."""
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def resolve_version(version: str | None, tag: str | None, pyproject: str) -> str:
    """The package version: --version as given (a leading v dropped), else --tag (a leading v dropped; it must equal
    pyproject's version), else pyproject's. Raises ValueError for a form the PCM schema does not accept or a tag that
    disagrees with pyproject.toml."""
    if version:
        chosen = version.strip().lstrip("vV")
    elif tag:
        chosen = tag.strip().lstrip("vV")
        if chosen != pyproject:
            raise ValueError(f"tag {tag!r} disagrees with pyproject.toml's version {pyproject}: bump it, or give "
                             f"--version to build it anyway")
    else:
        chosen = pyproject
    if not VERSION_PATTERN.fullmatch(chosen):
        raise ValueError(f"version {chosen!r}: KiCad needs major.minor.patch, e.g. 0.1.0")
    return chosen


def make_metadata(version: str, status: str) -> dict:
    """The package's metadata.json content (KiCad's PCM schema v1)."""
    assert len(DESCRIPTION) <= DESCRIPTION_MAX, len(DESCRIPTION)
    assert len(DESCRIPTION_FULL) <= DESCRIPTION_FULL_MAX, len(DESCRIPTION_FULL)
    person = {"name": "Andre Iwers", "contact": {"github": "https://github.com/afkiwers"}}
    return {
        "$schema": "https://go.kicad.org/pcm/schemas/v1",
        "name": NAME,
        "description": DESCRIPTION,
        "description_full": DESCRIPTION_FULL,
        "identifier": IDENTIFIER,
        "type": "plugin",
        "author": person,
        "maintainer": person,
        "license": "MIT",
        "resources": {"homepage": REPO, "github": REPO, "issues": f"{REPO}/issues"},
        "tags": ["kicad", "inventree", "bom"],
        "versions": [{"version": version, "status": status, "kicad_version": "10.0", "runtime": "ipc"}],
    }


def build(out: Path, version: str, status: str, working_tree: bool) -> Path:
    """Write the package zip into ``out`` and return its path."""
    from make_icons import package_icon

    files = working_files() if working_tree else committed_files()
    icon = io.BytesIO()
    package_icon(64).save(icon, format="PNG")
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{SLUG}-{version}-pcm.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("metadata.json", json.dumps(make_metadata(version, status), indent=2, ensure_ascii=False) + "\n")
        z.writestr("resources/icon.png", icon.getvalue())
        for dest, data in sorted(files.items()):
            z.writestr(dest, data)
    with zipfile.ZipFile(target) as z:              # what KiCad and the entry script need is there
        names = set(z.namelist())
    for need in ("metadata.json", "resources/icon.png", "plugins/plugin.json", "plugins/bom_action.py",
                 "plugins/requirements.txt", "plugins/inventree_bom/__init__.py", "plugins/inventree_bom/ui/app.py"):
        if need not in names:
            raise RuntimeError(f"{need} is missing from the package")
    return target


def main(argv: list[str] | None = None) -> int:
    """Build the package; returns the exit code."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "out" / "dist")
    ap.add_argument("--status", default="stable", choices=("stable", "testing", "development"))
    ap.add_argument("--version", help="the version to give the package instead of pyproject.toml's (a release's tag, "
                                      "a leading v is dropped)")
    ap.add_argument("--tag", help="a release tag: the version, which must equal pyproject.toml's")
    ap.add_argument("--working-tree", action="store_true",
                    help="pack the files as they are on disk instead of the last commit")
    args = ap.parse_args(argv)
    try:
        version = resolve_version(args.version, args.tag, pyproject_version())
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    target = build(args.out, version, args.status, args.working_tree)
    commit = git("rev-parse", "--short", "HEAD").decode().strip()
    print(target)
    print(f"  {target.stat().st_size / 1e6:.2f} MB, version {version} ({args.status}), from "
          f"{'the files on disk' if args.working_tree else 'commit ' + commit}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
