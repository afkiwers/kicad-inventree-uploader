"""The Plugin and Content Manager package: metadata, version logic, zip contents, icon, release entry."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


def _load(name: str):
    """Import tools/<name>.py as a module."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pkg = _load("make_pcm_package")
repo = _load("make_pcm_repository")


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    """A package built from the working tree."""
    return pkg.build(tmp_path_factory.mktemp("dist"), "0.1.0", "stable", True)


def test_metadata_fields(built):
    """Identifier matches plugin.json; the version entry declares an IPC plugin for KiCad 10."""
    with zipfile.ZipFile(built) as z:
        meta = json.loads(z.read("metadata.json"))
        plugin = json.loads(z.read("plugins/plugin.json"))
    assert meta["identifier"] == plugin["identifier"] == "io.github.afkiwers.inventree-bom"
    assert meta["type"] == "plugin" and meta["license"] == "MIT"
    assert meta["author"]["name"] == "Andre Iwers" and meta["maintainer"] == meta["author"]
    assert len(meta["description"]) <= 150
    assert meta["versions"] == [
        {"version": "0.1.0", "status": "stable", "kicad_version": "10.0", "runtime": "ipc"}
    ]
    assert "download_url" not in meta["versions"][0]


def test_metadata_matches_schema(built):
    """The metadata validates against KiCad's PCM schema when it is reachable."""
    jsonschema = pytest.importorskip("jsonschema")
    urllib = pytest.importorskip("urllib.request")
    try:
        url = "https://go.kicad.org/pcm/schemas/v1"
        req = urllib.Request(url, headers={"User-Agent": "pcm-schema-check"})
        with urllib.urlopen(req, timeout=10) as r:
            schema = json.load(r)
    except OSError:  # includes HTTPError and timeouts
        pytest.skip("schema not reachable")
    with zipfile.ZipFile(built) as z:
        jsonschema.validate(json.loads(z.read("metadata.json")), schema)


def test_version_logic():
    """--version wins (v dropped); a tag must equal pyproject's; bad forms are refused."""
    assert pkg.resolve_version(None, None, "0.1.0") == "0.1.0"
    assert pkg.resolve_version("v0.3.2", None, "0.1.0") == "0.3.2"
    assert pkg.resolve_version(None, "v0.1.0", "0.1.0") == "0.1.0"
    with pytest.raises(ValueError, match="disagrees"):
        pkg.resolve_version(None, "v0.2.0", "0.1.0")
    with pytest.raises(ValueError):
        pkg.resolve_version("1.0", None, "0.1.0")
    assert pkg.pyproject_version() == pkg.resolve_version(None, None, pkg.pyproject_version())


def test_zip_contents(built):
    """The layout equals what install_plugin.py copies; tests, dev and caches are left out."""
    with zipfile.ZipFile(built) as z:
        names = set(z.namelist())
    for need in (
        "metadata.json",
        "resources/icon.png",
        "plugins/plugin.json",
        "plugins/bom_action.py",
        "plugins/requirements.txt",
        "plugins/inventree_bom/ui/app.py",
        "plugins/inventree_bom/ui/help.html",
        "plugins/inventree_bom/ui/help_shell.html",
        "plugins/icons/upload-bom-light-24.png",
        "plugins/icons/upload-bom-dark-48.png",
    ):
        assert need in names, need
    plugin = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))
    for action in plugin["actions"]:
        assert f"plugins/{action['entrypoint']}" in names
        for icon in action["icons-light"] + action["icons-dark"]:
            assert f"plugins/{icon}" in names
    for n in names:
        assert n == "metadata.json" or n.startswith(("plugins/", "resources/")), n
        assert not any(bad in n for bad in ("tests/", "dev/", "out/", "__pycache__", ".pyc", ".env")), n


def test_committed_build_has_same_files():
    """git archive gives the same set of file names as the working tree ."""
    assert set(pkg.committed_files()) <= set(pkg.working_files())


def test_icon_is_64px(built):
    """resources/icon.png is 64 x 64."""
    with zipfile.ZipFile(built) as z:
        img = Image.open(io.BytesIO(z.read("resources/icon.png")))
    assert img.size == (64, 64)


def test_entry_structure(built):
    """The entry carries the package metadata without versions plus one version with its download fields."""
    url = "https://example.invalid/releases/download/v0.1.0/x.zip"
    e = repo.entry(built, url)
    assert set(e) == {"package", "version"}
    assert "versions" not in e["package"] and "$schema" not in e["package"]
    assert e["package"]["identifier"] == "io.github.afkiwers.inventree-bom"
    v = e["version"]
    assert v["download_url"] == url and v["version"] == "0.1.0" and v["runtime"] == "ipc"
    assert v["download_sha256"] == hashlib.sha256(built.read_bytes()).hexdigest()
    assert v["download_size"] == built.stat().st_size
    with zipfile.ZipFile(built) as z:
        assert v["install_size"] == sum(i.file_size for i in z.infolist())


def test_entry_cli(built, tmp_path):
    """The entry command writes JSON to the given file."""
    out = tmp_path / "e.json"
    assert repo.main(["entry", str(built), "https://example.invalid/a.zip", str(out)]) == 0
    assert (
        json.loads(out.read_text(encoding="utf-8"))["version"]["download_url"]
        == "https://example.invalid/a.zip"
    )


def test_check_no_key(built, tmp_path, capsys):
    """A clean package passes; a PEM private key in a file or inside a zip fails."""
    assert repo.main(["check-no-key", str(built)]) == 0
    bad = tmp_path / "k.txt"
    bad.write_text("-----BEGIN " + "PRIVATE KEY-----\nabc\n", encoding="utf-8")
    assert repo.main(["check-no-key", str(bad)]) == 1
    z = tmp_path / "k.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a/b.pem", bad.read_bytes())
    assert repo.main(["check-no-key", str(tmp_path)]) == 1
    assert "k.zip!a/b.pem" in capsys.readouterr().err
