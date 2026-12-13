"""Per-user settings and the InvenTree API token store.

``settings.json`` holds only non-secret preferences. The API token is NEVER written to it: it lives in the
operating system's credential store through the ``keyring`` package (service ``inventree-bom``, one entry per
normalised server URL).

WARNING about the plaintext fallback: when no usable keyring backend exists, ``set_token`` raises
``TokenStoreUnavailable`` unless the caller passes ``allow_plaintext_fallback=True``. The fallback writes the
token UNENCRYPTED to ``token.json`` beside ``settings.json``. On POSIX the file is made readable by the owner
only (mode 0o600); on Windows ``os.chmod`` cannot restrict it, so it is protected only by the user profile's
ACL. Offer it to the user as an explicit opt-in, never silently. Tokens are never logged.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit

import keyring
import keyring.errors

log = logging.getLogger(__name__)

SERVICE_NAME = "inventree-bom"
CONFIG_DIR_ENV = "INVENTREE_BOM_CONFIG_DIR"
SETTINGS_FILE = "settings.json"
TOKEN_FILE = "token.json"


class TokenStoreUnavailable(RuntimeError):
    """No usable secure token store (keyring backend) exists on this machine."""


@dataclass
class Settings:
    """User preferences; ``token`` is deliberately not a field (see the token functions)."""

    server_url: str = ""
    id_field: str = "InvenTree"
    link_unmatched_by_search: bool = False
    include_dnp: bool = False
    compress_references: bool = False
    validate_after_upload: bool = False
    verify_tls: bool = True
    timeout_s: float = 15.0
    last_targets: dict[str, int] = field(default_factory=dict)
    # Designators the user told the window to ignore (jumpers, test points: board parts that have no InvenTree
    # part), per board; keyed like ``last_targets`` (see :func:`board_key`). KiCad is never changed.
    ignored_parts: dict[str, list[str]] = field(default_factory=dict)
    # Plain-http server addresses (not on this computer) whose unencrypted token transfer the user accepted.
    insecure_confirmed: list[str] = field(default_factory=list)
    win_x: int | None = None
    win_y: int | None = None
    win_w: int | None = None
    win_h: int | None = None
    win_maximised: bool = False

    def set_last_target(self, board_path: str | os.PathLike[str], assembly_pk: int) -> None:
        """Remember the assembly chosen for ``board_path`` (key normalised by ``board_key``)."""
        self.last_targets[board_key(board_path)] = int(assembly_pk)

    def get_last_target(self, board_path: str | os.PathLike[str]) -> int | None:
        """Return the assembly last chosen for ``board_path``, or None."""
        return self.last_targets.get(board_key(board_path))

    def get_ignored(self, board_path: str | os.PathLike[str]) -> frozenset[str]:
        """Return the designators ignored for ``board_path`` (empty when none)."""
        return frozenset(self.ignored_parts.get(board_key(board_path), ()))

    def set_ignored(self, board_path: str | os.PathLike[str], refs: Iterable[str]) -> None:
        """Store the ignored designators of ``board_path`` (none: the board's entry is dropped).

        The dict is replaced, not changed in place, so a worker thread saving the settings at this moment
        never sees it change under it.
        """
        key = board_key(board_path)
        updated = {k: v for k, v in self.ignored_parts.items() if k != key}
        cleaned = _clean_refs(refs)
        if cleaned:
            updated[key] = cleaned
        self.ignored_parts = updated


def _clean_refs(refs: Iterable[object]) -> list[str]:
    """Distinct, stripped, non-blank string designators in natural order (``R2`` before ``R10``)."""
    unique = {r.strip() for r in refs if isinstance(r, str) and r.strip()}
    return sorted(unique, key=lambda t: [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", t)])


def board_key(board_path: str | os.PathLike[str]) -> str:
    """Normalise a board path into the key used by ``Settings.last_targets``."""
    return os.path.normcase(os.path.abspath(os.fspath(board_path)))


def settings_dir() -> Path:
    """Folder of settings.json: ``INVENTREE_BOM_CONFIG_DIR`` or the platform's per-user config folder."""
    override = os.environ.get(CONFIG_DIR_ENV)
    if override:
        return Path(override)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        # Safety net: a test that forgot to isolate itself must fail instead of overwriting real user data.
        raise RuntimeError(
            f"Refusing to use the real settings folder under pytest: set {CONFIG_DIR_ENV} to a temporary "
            "folder (tests/conftest.py does this for every test)."
        )
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "InvenTreeBOM"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "InvenTreeBOM"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else Path.home() / ".config") / "inventree-bom"


def settings_path() -> Path:
    """Full path of settings.json."""
    return settings_dir() / SETTINGS_FILE


def _atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    """Write ``text`` (UTF-8) to ``path`` through a temp file in the same folder and ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None and os.name == "posix":
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _coerce(value: object, default: object) -> object:
    """Return ``value`` if it has the type of ``default`` (int ok for float), else raise ValueError."""
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
    elif isinstance(default, float):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    elif isinstance(default, str):
        if isinstance(value, str):
            return value
    raise ValueError("wrong type")


def load() -> Settings:
    """Read settings.json; a missing file gives defaults, a corrupt one is moved to ``.bad`` first.

    Unknown keys are ignored (forward compatible) and wrongly typed values fall back to their defaults.
    """
    path = settings_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings()
    except OSError as exc:
        log.warning("cannot read %s: %s; using defaults", path, exc)
        return Settings()
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("top level is not an object")
    except ValueError as exc:
        bad = path.with_name(path.name + ".bad")
        log.warning("%s is corrupt (%s); moved to %s, using defaults", path, exc, bad)
        try:
            os.replace(path, bad)
        except OSError as exc2:
            log.warning("could not rename the corrupt settings file: %s", exc2)
        return Settings()
    return _from_dict(data)


def _from_dict(data: dict) -> Settings:
    """Build Settings from a decoded JSON object, skipping unknown keys and wrongly typed values."""
    result = Settings()
    for f in fields(Settings):
        if f.name not in data:
            continue
        value = data[f.name]
        try:
            if f.name == "insecure_confirmed":
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise ValueError("not a list of strings")
            elif f.name == "last_targets":
                if not isinstance(value, dict):
                    raise ValueError("not an object")
                value = {
                    board_key(k): int(v)
                    for k, v in value.items()
                    if isinstance(v, int) and not isinstance(v, bool)
                }
            elif f.name == "ignored_parts":
                if not isinstance(value, dict):
                    raise ValueError("not an object")
                cleaned = {board_key(k): _clean_refs(v) for k, v in value.items() if isinstance(v, list)}
                value = {k: v for k, v in cleaned.items() if v}
            elif f.name.startswith("win_") and f.name != "win_maximised":
                if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
                    raise ValueError("not an integer")
            else:
                value = _coerce(value, getattr(result, f.name))
        except ValueError:
            log.warning("settings key %r has an unusable value; using its default", f.name)
            continue
        setattr(result, f.name, value)
    return result


def save(settings: Settings) -> Path:
    """Write ``settings`` to settings.json atomically (UTF-8) and return its path."""
    path = settings_path()
    _atomic_write(path, json.dumps(asdict(settings), indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return path


# --------------------------------------------------------------------------- server URLs


def normalise_server_url(url: str) -> str:
    """Return the canonical form of an InvenTree server URL.

    Strips whitespace and a trailing slash (and a trailing ``/api``: the REST root is not the server address),
    lowercases scheme and host, adds ``https://`` when no scheme is given. Raises ValueError for non-http(s)
    schemes, a missing host or embedded credentials (user:pass@host).
    """
    text = (url or "").strip()
    if not text:
        raise ValueError("The server URL is empty.")
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise ValueError(f"The server URL is not valid: {exc}") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"The server URL must start with http:// or https:// (got {scheme}://).")
    if "@" in parts.netloc or parts.username or parts.password:
        raise ValueError("The server URL must not contain a user name or password; use the API token.")
    if not host:
        raise ValueError("The server URL has no host name.")
    host = host.lower()
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = host if port is None else f"{host}:{port}"
    path = parts.path.rstrip("/")
    if path.lower().endswith("/api"):
        path = path[: -len("/api")]
    return f"{scheme}://{netloc}{path}"


def is_insecure_url(url: str) -> bool:
    """Return True for plain http:// to a host that is not loopback (localhost, 127.0.0.0/8, ::1)."""
    parts = urlsplit(normalise_server_url(url))
    if parts.scheme != "http":
        return False
    host = (parts.hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


# --------------------------------------------------------------------------- token store


def _token_file() -> Path:
    """Path of the opt-in plaintext fallback file."""
    return settings_dir() / TOKEN_FILE


def _read_token_file() -> dict[str, str]:
    """Read the fallback file (url -> token); empty when missing or unreadable."""
    try:
        data = json.loads(_token_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return (
        {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}
        if isinstance(data, dict)
        else {}
    )


def _write_token_file(tokens: dict[str, str]) -> None:
    """Write the fallback file atomically, owner-only on POSIX (Windows: user-profile ACL only)."""
    if not tokens:
        try:
            _token_file().unlink()
        except FileNotFoundError:
            pass
        return
    _atomic_write(_token_file(), json.dumps(tokens, indent=2), mode=0o600)


# Backends of the operating system's own credential stores (Windows Credential Manager, macOS Keychain,
# Secret Service / KWallet on Linux): tests must never reach these.
_REAL_KEYRING_MODULES = (
    "keyring.backends.Windows",
    "keyring.backends.macOS",
    "keyring.backends.SecretService",
    "keyring.backends.kwallet",
    "keyring.backends.libsecret",
    "keyring.backends.chainer",
)


def _keyring_usable() -> bool:
    """Return True when the active keyring backend is a real one (not the fail / null backend)."""
    try:
        backend = keyring.get_keyring()
    except Exception:  # noqa: BLE001 - any backend-loading problem means unusable
        return False
    if type(backend).__module__.startswith("keyring.backends.fail"):
        return False
    if type(backend).__module__.startswith("keyring.backends.null"):
        return False
    if os.environ.get("PYTEST_CURRENT_TEST") and type(backend).__module__.startswith(_REAL_KEYRING_MODULES):
        # Safety net: never read or write the user's real credential store from a test.
        raise RuntimeError(
            f"Refusing to use the real OS keyring ({type(backend).__module__}) under pytest: install an "
            "in-memory backend with keyring.set_keyring (tests/conftest.py does this for every test)."
        )
    return getattr(backend, "priority", 1) > 0


def _keyring_get(key: str) -> str | None:
    """Fetch from the keyring; None when absent or when the keyring is unavailable."""
    if not _keyring_usable():
        return None
    try:
        return keyring.get_password(SERVICE_NAME, key)
    except keyring.errors.KeyringError:
        return None


def get_token(server_url: str) -> str | None:
    """Return the stored token for ``server_url`` (keyring first, then the fallback file), or None."""
    key = normalise_server_url(server_url)
    return _keyring_get(key) or _read_token_file().get(key) or None


def set_token(server_url: str, token: str, allow_plaintext_fallback: bool = False) -> str:
    """Store ``token`` for ``server_url``; return "keyring" or "file" (where it went).

    Raises TokenStoreUnavailable when there is no usable keyring and the plaintext fallback was not allowed
    (see the module docstring for what the fallback means).
    """
    key = normalise_server_url(server_url)
    if not token:
        raise ValueError("The token is empty.")
    if _keyring_usable():
        try:
            keyring.set_password(SERVICE_NAME, key, token)
        except keyring.errors.KeyringError as exc:
            if not allow_plaintext_fallback:
                raise TokenStoreUnavailable(f"The system credential store refused the token: {exc}") from exc
        else:
            # A token moved into the keyring must not linger in the plaintext file.
            tokens = _read_token_file()
            if tokens.pop(key, None) is not None:
                _write_token_file(tokens)
            return "keyring"
    elif not allow_plaintext_fallback:
        raise TokenStoreUnavailable(
            "No secure credential store (keyring backend) is available on this machine. The token can only "
            "be saved unencrypted in your user folder if you explicitly allow that."
        )
    tokens = _read_token_file()
    tokens[key] = token
    _write_token_file(tokens)
    return "file"


def delete_token(server_url: str) -> None:
    """Remove the token for ``server_url`` from the keyring and the fallback file (missing is fine)."""
    key = normalise_server_url(server_url)
    if _keyring_usable():
        try:
            keyring.delete_password(SERVICE_NAME, key)
        except keyring.errors.PasswordDeleteError:
            pass
        except keyring.errors.KeyringError as exc:
            raise TokenStoreUnavailable(f"The system credential store failed: {exc}") from exc
    tokens = _read_token_file()
    if tokens.pop(key, None) is not None:
        _write_token_file(tokens)


def token_storage_kind(server_url: str) -> str | None:
    """Where the token for ``server_url`` is kept: "keyring", "file" or None (no token stored)."""
    key = normalise_server_url(server_url)
    if _keyring_get(key):
        return "keyring"
    if _read_token_file().get(key):
        return "file"
    return None
