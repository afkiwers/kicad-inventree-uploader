"""Smoke tests: package imports, plugin manifest, and (marked ``server``) the dev InvenTree server."""

import json
from pathlib import Path

import pytest
import requests

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"


def test_package_imports():
    import inventree_bom
    import inventree_bom.ui.app

    assert inventree_bom.__version__ == "0.2.0"
    assert callable(inventree_bom.ui.app.plugin_main)


def test_plugin_manifest():
    manifest = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["$schema"] == "https://go.kicad.org/api/schemas/v1"
    assert manifest["identifier"] == "io.github.afkiwers.inventree-bom"
    assert manifest["runtime"]["type"] == "python"
    assert manifest["runtime"]["min_version"] == "3.11"
    assert len(manifest["actions"]) == 1
    action = manifest["actions"][0]
    assert action["identifier"] == "upload-bom"
    assert action["show-button"] is True
    assert action["scopes"] == ["pcb"]
    assert (PLUGIN / action["entrypoint"]).is_file()
    for key in ("icons-light", "icons-dark"):
        assert len(action[key]) == 2
        for icon in action[key]:
            assert (PLUGIN / icon).is_file(), icon


@pytest.mark.server
def test_server_reports_version(inventree_server):
    url, token = inventree_server
    r = requests.get(f"{url}/api/", headers={"Authorization": f"Token {token}"}, timeout=10)
    r.raise_for_status()
    assert r.json()["version"]
