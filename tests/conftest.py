"""Shared fixtures: the dev InvenTree server (dev/docker-compose.yml) for tests marked ``server``."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import keyring
import keyring.backend
import keyring.errors
import pytest
import requests

ENV_FILE = Path(__file__).resolve().parents[1] / "dev" / ".env.test"


def _load_env() -> dict[str, str]:
    """Parse dev/.env.test (KEY=VALUE lines); empty when the file is missing. Never logs values."""
    if not ENV_FILE.is_file():
        return {}
    env = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


class MemoryKeyring(keyring.backend.KeyringBackend):
    """In-memory keyring: tests never reach the user's real credential store."""

    priority = 1

    def __init__(self):
        """Start with an empty store keyed by (service, user name)."""
        super().__init__()
        self.store = {}

    def get_password(self, service, username):
        """Return the stored secret or None."""
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        """Store a secret."""
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        """Forget a secret (missing is fine)."""
        self.store.pop((service, username), None)


_SESSION_STATE: dict = {}


def pytest_configure(config):
    """Isolate the user's settings folder and keyring before any test module is imported or run.

    Without this a test that builds a window or calls settings.save() would overwrite the real
    ``%LOCALAPPDATA%\\InvenTreeBOM\\settings.json`` (it did once) and use the real OS credential store.
    """
    tmp = tempfile.TemporaryDirectory(prefix="inventree_bom_test_cfg_")
    _SESSION_STATE["tmp"] = tmp
    _SESSION_STATE["old_env"] = os.environ.get("INVENTREE_BOM_CONFIG_DIR")
    _SESSION_STATE["old_keyring"] = keyring.get_keyring()
    os.environ["INVENTREE_BOM_CONFIG_DIR"] = tmp.name
    keyring.set_keyring(MemoryKeyring())


def pytest_unconfigure(config):
    """Restore the environment and keyring that ``pytest_configure`` replaced."""
    old_env = _SESSION_STATE.get("old_env")
    if old_env is None:
        os.environ.pop("INVENTREE_BOM_CONFIG_DIR", None)
    else:
        os.environ["INVENTREE_BOM_CONFIG_DIR"] = old_env
    if "old_keyring" in _SESSION_STATE:
        keyring.set_keyring(_SESSION_STATE["old_keyring"])
    tmp = _SESSION_STATE.get("tmp")
    if tmp is not None:
        tmp.cleanup()


@pytest.fixture(autouse=True)
def _isolated_user_data(tmp_path, monkeypatch):
    """Per test: a private settings folder and a fresh in-memory keyring, restored afterwards."""
    monkeypatch.setenv("INVENTREE_BOM_CONFIG_DIR", str(tmp_path / "user_cfg"))
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(old)


@pytest.fixture
def inventree_server():
    """Return ``(url, token)`` of the dev server, or skip with the reason when it is not available."""
    env = _load_env()
    url, token = env.get("INVENTREE_TEST_URL"), env.get("INVENTREE_TEST_TOKEN")
    if not url or not token:
        pytest.skip("dev/.env.test missing: start the dev server and run dev/seed.py (see dev/README.md)")
    # "localhost" resolves to ::1 first on Windows and every request then waits ~2 s for the refused IPv6
    # connection before falling back to IPv4; the Docker server listens on IPv4, so use the address directly.
    url = url.replace("//localhost", "//127.0.0.1")
    try:
        requests.get(f"{url}/api/", timeout=5).raise_for_status()
    except requests.RequestException:
        pytest.skip(f"dev InvenTree server at {url} is not reachable (see dev/README.md)")
    return url, token
