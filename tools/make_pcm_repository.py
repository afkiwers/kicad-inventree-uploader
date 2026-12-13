"""Release helpers for the KiCad Plugin and Content Manager (the same entry format as the other plugins of the
shared KiCad repository, which consumes these entries from every project's releases).

    python tools/make_pcm_repository.py entry ZIP URL OUT.json
        # one release's version entry: the package's metadata.json (from inside ZIP, as make_pcm_package.py wrote
        # it) and the download fields KiCad needs (URL, SHA-256, sizes), uploaded beside the zip as <zip>.pcm.json
    python tools/make_pcm_repository.py check-no-key FILE_OR_DIR ...
        # fails when a private key (PEM) is inside: the checkout and the built packages are checked before upload

The archive's own metadata.json has no download_* fields (KiCad's rule); they are only in the entry.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

PEM = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")


def entry(zip_path: Path, url: str) -> dict:
    """{"package": the package's metadata without its versions, "version": its one version with download_url,
    download_sha256, download_size and install_size (the sum of the files' unpacked sizes)}."""
    data = zip_path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        meta = json.loads(z.read("metadata.json"))
        install = sum(i.file_size for i in z.infolist())
    (version,) = meta.pop("versions")
    meta.pop("$schema", None)
    version.update(download_url=url, download_sha256=hashlib.sha256(data).hexdigest(), download_size=len(data),
                   install_size=install)
    return {"package": meta, "version": version}


def key_inside(path: Path) -> list[str]:
    """The files under `path` (a file, a folder, or the files inside a zip) that hold a PEM private key."""
    found = []
    files = [p for p in path.rglob("*") if p.is_file() and ".git" not in p.parts] if path.is_dir() else [path]
    for p in files:
        data = p.read_bytes()
        if PEM.search(data):
            found.append(str(p))
        if p.suffix == ".zip":
            with zipfile.ZipFile(p) as z:
                found += [f"{p}!{n}" for n in z.namelist() if PEM.search(z.read(n))]
    return found


def main(argv: list[str] | None = None) -> int:
    """The two commands (see the module's docstring)."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("entry")
    e.add_argument("zip", type=Path)
    e.add_argument("url")
    e.add_argument("out", type=Path)
    c = sub.add_parser("check-no-key")
    c.add_argument("paths", type=Path, nargs="+")
    args = ap.parse_args(argv)
    if args.cmd == "entry":
        args.out.write_text(json.dumps(entry(args.zip, args.url), indent=2) + "\n", encoding="utf-8")
        print(args.out)
    else:
        found = [f for p in args.paths for f in key_inside(p)]
        if found:
            print("a private key is in: " + ", ".join(found), file=sys.stderr)
            return 1
        print("no private key found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
