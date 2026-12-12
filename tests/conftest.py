"""Shared fixtures: the dev InvenTree server (dev/docker-compose.yml) for tests marked ``server``."""

from __future__ import annotations

from pathlib import Path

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


@pytest.fixture
def inventree_server():
    """Return ``(url, token)`` of the dev server, or skip with the reason when it is not available."""
    env = _load_env()
    url, token = env.get("INVENTREE_TEST_URL"), env.get("INVENTREE_TEST_TOKEN")
    if not url or not token:
        pytest.skip("dev/.env.test missing: start the dev server and run dev/seed.py (see dev/README.md)")
    try:
        requests.get(f"{url}/api/", timeout=5).raise_for_status()
    except requests.RequestException:
        pytest.skip(f"dev InvenTree server at {url} is not reachable (see dev/README.md)")
    return url, token
