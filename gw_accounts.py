"""Account registry and per-account isolation for gwscli.

gwscli keeps its OAuth client and tokens as plain files under the OS config folder
(``%APPDATA%\\gwscli`` on Windows). It has no account or config-dir option, so each account
gets its own fake config root and every subprocess for that account points the OS config
variables (``APPDATA``/``LOCALAPPDATA`` on Windows, ``HOME``/``XDG_*`` elsewhere) at it.

The user's existing sign-in is offered in place as the account ``system``: no variable is
overridden for it, and this module never writes inside that store.

Everything lives under ``<hermes home>/plugin-data/gwscli-workspace/`` and is resolved on
every call, so it follows the active Hermes profile.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

PLUGIN_NAME = "gwscli-workspace"
SYSTEM_ALIAS = "system"
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
REGISTRY_FILE = "accounts.json"
_REGISTRY_VERSION = 1
_lock = threading.RLock()


class AccountError(ValueError):
    """An unknown, invalid or unavailable account; the message is safe to show the model."""


@dataclass(frozen=True)
class Account:
    alias: str
    email: str = ""
    home: Optional[Path] = None  # None: the system store, used in place
    is_default: bool = False

    @property
    def is_system(self) -> bool:
        return self.home is None

    def describe(self) -> str:
        return f"{self.alias} ({self.email})" if self.email else self.alias


# ─── Paths ────────────────────────────────────────────────────────────────────


def data_dir() -> Path:
    """``<hermes home>/plugin-data/gwscli-workspace/`` (created on demand)."""
    from plugins.plugin_storage import plugin_data_dir

    return plugin_data_dir(PLUGIN_NAME)


def accounts_root() -> Path:
    return data_dir() / "accounts"


def default_files_dir() -> Path:
    path = data_dir() / "files"
    path.mkdir(parents=True, exist_ok=True)
    return path


def account_home(alias: str) -> Path:
    return accounts_root() / validate_alias(alias)


def config_dir_for_home(home: Path) -> Path:
    """Where gwscli keeps its files inside an isolated account home."""
    if os.name == "nt":
        return home / "AppData" / "Roaming" / "gwscli"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "gwscli"
    return home / ".config" / "gwscli"


def system_store_dir() -> Path:
    """gwscli's own config folder for the OS user (the ``system`` account)."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "gwscli"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "gwscli"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "gwscli"


def env_overrides(account: Account) -> dict[str, str]:
    """Environment variables that point gwscli at *account*'s isolated store."""
    if account.home is None:
        return {}
    home = account.home
    if os.name == "nt":
        roaming = home / "AppData" / "Roaming"
        local = home / "AppData" / "Local"
        roaming.mkdir(parents=True, exist_ok=True)
        local.mkdir(parents=True, exist_ok=True)
        return {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)}
    home.mkdir(parents=True, exist_ok=True)
    overrides = {"HOME": str(home)}
    if sys.platform != "darwin":
        overrides.update(
            XDG_CONFIG_HOME=str(home / ".config"),
            XDG_DATA_HOME=str(home / ".local" / "share"),
            XDG_STATE_HOME=str(home / ".local" / "state"),
            XDG_CACHE_HOME=str(home / ".cache"),
        )
    return overrides


# ─── Registry ─────────────────────────────────────────────────────────────────


def validate_alias(alias: str) -> str:
    alias = (alias or "").strip().lower()
    if not ALIAS_RE.fullmatch(alias):
        raise AccountError(
            f"Invalid account name {alias!r}: use 1-32 lowercase letters, digits, '-' or '_', "
            "starting with a letter or digit."
        )
    return alias


def _registry_path() -> Path:
    return data_dir() / REGISTRY_FILE


def load_registry() -> dict[str, Any]:
    path = _registry_path()
    with _lock:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as exc:
            raise AccountError(f"Could not read the account list at {path}: {exc}") from exc
    accounts = raw.get("accounts") if isinstance(raw, dict) else None
    return {
        "version": _REGISTRY_VERSION,
        "default": raw.get("default") if isinstance(raw, dict) else None,
        "accounts": accounts if isinstance(accounts, dict) else {},
    }


def save_registry(registry: dict[str, Any]) -> None:
    """Atomic write: a reader never sees a half-written file."""
    path = _registry_path()
    payload = json.dumps(registry, indent=2, sort_keys=True)
    with _lock:
        fd, tmp = tempfile.mkstemp(prefix=".accounts-", suffix=".json", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def list_accounts(include_system: bool = True) -> list[Account]:
    registry = load_registry()
    default = registry.get("default")
    out: list[Account] = []
    if include_system:
        sys_meta = registry["accounts"].get(SYSTEM_ALIAS) or {}
        out.append(Account(SYSTEM_ALIAS, str(sys_meta.get("email") or ""), None, False))
    for alias in sorted(registry["accounts"]):
        if alias == SYSTEM_ALIAS or not ALIAS_RE.fullmatch(alias):
            continue
        meta = registry["accounts"][alias] or {}
        out.append(Account(alias, str(meta.get("email") or ""), accounts_root() / alias, False))
    if not out:
        return out
    names = [a.alias for a in out]
    chosen = default if default in names else names[0]
    return [Account(a.alias, a.email, a.home, a.alias == chosen) for a in out]


def resolve(alias: Optional[str], include_system: bool = True) -> Account:
    accounts = list_accounts(include_system)
    if not accounts:
        raise AccountError(
            "No Google account is set up. Ask the user to run `hermes gwscli login <name>` "
            "in a terminal."
        )
    if not alias:
        return next(a for a in accounts if a.is_default)
    wanted = alias.strip().lower()
    for account in accounts:
        if account.alias == wanted or (account.email and account.email.lower() == wanted):
            return account
    known = ", ".join(a.describe() for a in accounts)
    raise AccountError(f"Unknown account {alias!r}. Known accounts: {known}.")


def add_account(alias: str, email: str = "") -> Account:
    alias = validate_alias(alias)
    with _lock:
        registry = load_registry()
        meta = registry["accounts"].get(alias) or {}
        meta.setdefault("created", int(time.time()))
        if email:
            meta["email"] = email
        registry["accounts"][alias] = meta
        # No implicit default: with none chosen, list_accounts() falls back to the system
        # account (or the first one), so signing in a new account never changes where
        # unnamed requests go. `hermes gwscli default <name>` changes it explicitly.
        save_registry(registry)
    home = None if alias == SYSTEM_ALIAS else account_home(alias)
    return Account(alias, str(meta.get("email") or ""), home)


def set_email(alias: str, email: str) -> None:
    add_account(alias, email)


def set_default(alias: str, include_system: bool = True) -> None:
    alias = validate_alias(alias)
    if alias not in {a.alias for a in list_accounts(include_system)}:
        raise AccountError(f"Unknown account {alias!r}.")
    with _lock:
        registry = load_registry()
        registry["default"] = alias
        save_registry(registry)


def remove_account(alias: str) -> None:
    alias = validate_alias(alias)
    with _lock:
        registry = load_registry()
        registry["accounts"].pop(alias, None)
        if registry.get("default") == alias:
            registry["default"] = None
        save_registry(registry)
