"""Tests for inventree_bom.settings (never touches the real config folder or keyring)."""

from __future__ import annotations

import json
import os
import sys

import keyring
import keyring.backend
import keyring.backends.fail
import keyring.errors
import pytest

from inventree_bom import settings as st


class MemoryKeyring(keyring.backend.KeyringBackend):
    """Tiny in-memory keyring."""

    priority = 1

    def __init__(self):
        super().__init__()
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        try:
            del self.store[(service, username)]
        except KeyError:
            raise keyring.errors.PasswordDeleteError("missing") from None


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    """Point the config folder at tmp_path and install a failing keyring by default."""
    monkeypatch.setenv(st.CONFIG_DIR_ENV, str(tmp_path / "cfg"))
    old = keyring.get_keyring()
    keyring.set_keyring(keyring.backends.fail.Keyring())
    yield tmp_path / "cfg"
    keyring.set_keyring(old)


@pytest.fixture
def mem_keyring():
    """Install the in-memory keyring (the cfg fixture restores the original afterwards)."""
    kr = MemoryKeyring()
    keyring.set_keyring(kr)
    return kr


def test_defaults_when_missing():
    assert st.load() == st.Settings()


def test_round_trip():
    s = st.Settings(server_url="https://x", include_dnp=True, timeout_s=3.5, win_x=1, win_maximised=True)
    s.set_last_target("a/b.kicad_pcb", 7)
    st.save(s)
    assert st.load() == s


def test_corrupt_file(cfg):
    cfg.mkdir()
    (cfg / "settings.json").write_text("{not json", encoding="utf-8")
    assert st.load() == st.Settings()
    assert (cfg / "settings.json.bad").exists()
    assert not (cfg / "settings.json").exists()


def test_non_object_is_corrupt(cfg):
    cfg.mkdir()
    (cfg / "settings.json").write_text("[1]", encoding="utf-8")
    assert st.load() == st.Settings()
    assert (cfg / "settings.json.bad").exists()


def test_unknown_keys_and_partial_and_bad_types(cfg):
    cfg.mkdir()
    (cfg / "settings.json").write_text(
        json.dumps({"future": 1, "include_dnp": True, "timeout_s": "x", "verify_tls": 5}), encoding="utf-8"
    )
    s = st.load()
    assert s.include_dnp is True
    assert s.timeout_s == 15.0 and s.verify_tls is True


def test_atomic_write_leaves_no_temp(cfg):
    st.save(st.Settings(server_url="https://x"))
    st.save(st.Settings(server_url="https://y"))
    assert sorted(p.name for p in cfg.iterdir()) == ["settings.json"]


def test_last_targets_normalised():
    s = st.Settings()
    s.set_last_target("dir/../board.kicad_pcb", 3)
    assert s.get_last_target(os.path.abspath("board.kicad_pcb")) == 3
    assert list(s.last_targets) == [os.path.normcase(os.path.abspath("board.kicad_pcb"))]
    if sys.platform == "win32":
        assert s.get_last_target("BOARD.KICAD_PCB") == 3


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("https://Inv.Example.COM/", "https://inv.example.com"),
        ("  inv.example.com  ", "https://inv.example.com"),
        ("http://localhost:8000/", "http://localhost:8000"),
        ("localhost:8000", "https://localhost:8000"),
        ("https://h/sub/path///", "https://h/sub/path"),
        ("HTTP://[::1]:80", "http://[::1]:80"),
    ],
)
def test_normalise_ok(raw, expected):
    assert st.normalise_server_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "ftp://h", "file:///etc/passwd", "https://u:p@h", "https://u@h", "https://", "https://h:abc"],
)
def test_normalise_rejects(raw):
    with pytest.raises(ValueError):
        st.normalise_server_url(raw)


@pytest.mark.parametrize(
    "url, insecure",
    [
        ("http://example.com", True),
        ("http://192.168.1.5:8000", True),
        ("https://example.com", False),
        ("http://localhost:8000", False),
        ("http://127.0.0.1", False),
        ("http://127.5.5.5", False),
        ("http://[::1]:8000", False),
        ("example.com", False),
    ],
)
def test_is_insecure(url, insecure):
    assert st.is_insecure_url(url) is insecure


def test_token_keyring_round_trip(mem_keyring, cfg):
    assert st.token_storage_kind("https://a.example/") is None
    assert st.set_token("https://A.example/", "tok1") == "keyring"
    assert st.get_token("https://a.example") == "tok1"
    assert st.token_storage_kind("https://a.example") == "keyring"
    assert ("inventree-bom", "https://a.example") in mem_keyring.store
    st.set_token("https://b.example", "tok2")
    assert st.get_token("https://a.example") == "tok1"
    assert st.get_token("https://b.example") == "tok2"
    st.delete_token("https://a.example")
    assert st.get_token("https://a.example") is None
    st.delete_token("https://a.example")  # deleting again is fine
    assert not (cfg / "token.json").exists()


def test_no_keyring_raises_and_writes_nothing(cfg):
    with pytest.raises(st.TokenStoreUnavailable):
        st.set_token("https://a.example", "tok")
    assert not (cfg / "token.json").exists()
    assert st.get_token("https://a.example") is None


def test_no_keyring_error_from_backend(monkeypatch, cfg):
    def boom(*a, **k):
        raise keyring.errors.NoKeyringError("none")

    monkeypatch.setattr(keyring, "get_keyring", boom)
    with pytest.raises(st.TokenStoreUnavailable):
        st.set_token("https://a.example", "tok")
    assert st.get_token("https://a.example") is None


def test_plaintext_fallback_only_when_allowed(cfg):
    assert st.set_token("https://a.example", "tok", allow_plaintext_fallback=True) == "file"
    path = cfg / "token.json"
    assert path.exists()
    if os.name == "posix":
        assert (path.stat().st_mode & 0o777) == 0o600
    assert st.get_token("https://a.example") == "tok"
    assert st.token_storage_kind("https://a.example") == "file"
    st.delete_token("https://a.example")
    assert not path.exists()
    assert st.token_storage_kind("https://a.example") is None


def test_keyring_set_removes_stale_file_token(cfg):
    st.set_token("https://a.example", "old", allow_plaintext_fallback=True)
    keyring.set_keyring(MemoryKeyring())
    assert st.set_token("https://a.example", "new") == "keyring"
    assert not (cfg / "token.json").exists()
    assert st.get_token("https://a.example") == "new"


def test_token_never_in_settings(mem_keyring, cfg):
    st.set_token("https://a.example", "SECRET-TOKEN-123")
    st.save(st.Settings(server_url="https://a.example"))
    assert "SECRET-TOKEN-123" not in (cfg / "settings.json").read_text(encoding="utf-8")
    assert "token" not in {f for f in json.loads((cfg / "settings.json").read_text(encoding="utf-8"))}
