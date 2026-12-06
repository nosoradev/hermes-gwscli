"""``hermes gwscli ...``: account setup, run by the user in a terminal.

Sign-in opens a browser and waits on a loopback redirect, so it never runs from an agent
session. Each account's sign-in lives in its own folder; the user's existing gwscli sign-in
(the ``system`` account) is only read, except by ``login system``, which runs plain
``gwscli auth login`` against it, as the user would themselves.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

from . import gw_accounts as accounts
from . import gw_runner as runner
from . import gw_tools as tools

CLIENT_FILE = "client_credentials.json"


def register_cli(parser: argparse.ArgumentParser) -> None:
    subs = parser.add_subparsers(dest="gwscli_command", required=False)

    p_login = subs.add_parser("login", help="Sign a Google account in (opens a browser)")
    p_login.add_argument("alias", help="Short account name, e.g. work or personal ('system' is your existing gwscli sign-in)")
    p_login.add_argument(
        "targets", nargs="*",
        help="What to authorize, as gwscli auth login takes it: services (gmail calendar) or "
             "\"service action\" pairs. Empty authorizes every service.",
    )
    p_login.add_argument("--bundle", choices=["readonly"], help="Authorize read-only scopes only")
    p_login.add_argument("--email", default="", help="Email to show for this account (gwscli can only read it with the People API enabled)")
    p_login.add_argument(
        "--client-file", default="",
        help="OAuth client JSON from Google Cloud Console. Needed the first time an account signs in; "
             "gwscli itself reads it (the plugin never opens credential files).",
    )

    subs.add_parser("list", help="List accounts and their sign-in status")

    p_status = subs.add_parser("status", help="Show gwscli auth status for one account")
    p_status.add_argument("alias", nargs="?", default="", help="Account name (default: the default account)")

    p_default = subs.add_parser("default", help="Choose the account used when none is named")
    p_default.add_argument("alias")

    p_logout = subs.add_parser("logout", help="Sign an account out and delete its folder")
    p_logout.add_argument("alias")
    p_logout.add_argument("--yes", action="store_true", help="Delete the account folder without asking")

    subs.add_parser("where", help="Show where accounts and the upload folder live")


def make_dispatch(settings: "tools.Settings") -> Callable[[argparse.Namespace], int]:
    def dispatch(args: argparse.Namespace) -> int:
        command = getattr(args, "gwscli_command", None) or "list"
        handler = {
            "login": _cmd_login, "list": _cmd_list, "status": _cmd_status,
            "default": _cmd_default, "logout": _cmd_logout, "where": _cmd_where,
        }.get(command)
        if handler is None:
            print(f"Unknown command: {command}", file=sys.stderr)
            return 2
        try:
            return handler(args, settings)
        except accounts.AccountError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    return dispatch


def _need_binary(settings: "tools.Settings") -> str | None:
    binary = runner.resolve_binary(settings.gwscli_path())
    if not binary:
        print(tools.INSTALL_HINT, file=sys.stderr)
    return binary


def _env_for(settings: "tools.Settings", account: accounts.Account) -> dict[str, str]:
    return runner.build_env(accounts.env_overrides(account), settings.telemetry_off())


def _interactive(binary: str, argv: list[str], env: dict[str, str]) -> int:
    """Run gwscli attached to this terminal (it prints a URL and may prompt)."""
    try:
        return subprocess.run([binary, *argv], env=env).returncode
    except KeyboardInterrupt:
        return 130


def _prepare_client(settings: "tools.Settings", binary: str, account: accounts.Account,
                    client_file: str) -> bool:
    """Give the account's own gwscli folder an OAuth client, through gwscli itself.

    The plugin never reads or copies a credential file: the user names their client JSON and
    ``gwscli auth setup`` loads it. An account that already has one (a re-login) keeps it.
    """
    assert account.home is not None
    env = _env_for(settings, account)
    config_dir = accounts.config_dir_for_home(account.home)
    config_dir.mkdir(parents=True, exist_ok=True)
    if client_file:
        path = Path(client_file).expanduser().resolve()
        if not path.is_file():
            print(f"Error: no such file: {path}", file=sys.stderr)
            return False
        # Safe: `auth setup` clears tokens only inside this account's own folder.
        return _interactive(binary, ["auth", "setup", f"--oauth_client_file={path}"], env) == 0
    if (config_dir / CLIENT_FILE).exists():
        return True
    print(
        "Error: this account has no OAuth client yet. Pass --client-file with the client JSON "
        "you downloaded from Google Cloud Console (APIs & Services > Credentials, Desktop app).",
        file=sys.stderr,
    )
    return False


def _cmd_login(args: argparse.Namespace, settings: "tools.Settings") -> int:
    binary = _need_binary(settings)
    if not binary:
        return 1
    alias = accounts.validate_alias(args.alias)
    if alias == accounts.SYSTEM_ALIAS:
        account = accounts.Account(alias)
    else:
        account = accounts.Account(alias, home=accounts.account_home(alias))
        if not _prepare_client(settings, binary, account, args.client_file):
            return 1
    argv = ["auth", "login", *args.targets]
    if args.bundle:
        argv.append(f"--bundle={args.bundle}")
    print(f"Signing in account '{alias}'. Open the link gwscli prints and choose the Google account for it.")
    code = _interactive(binary, argv, _env_for(settings, account))
    if code != 0:
        print(f"gwscli auth login exited with code {code}; account '{alias}' was not changed.", file=sys.stderr)
        return code or 1
    tools.clear_caches()
    status = tools.account_status(settings, binary, account, refresh=True)
    if not status.get("signed_in"):
        print(f"Sign-in did not complete for '{alias}'.", file=sys.stderr)
        return 1
    accounts.add_account(alias, args.email or status.get("email", ""))
    tools.clear_caches()
    access = ", ".join(f"{k} ({v})" for k, v in (status.get("access") or {}).items()) or "unknown"
    print(f"Account '{alias}' is ready. Access: {access}")
    return 0


def _cmd_list(args: argparse.Namespace, settings: "tools.Settings") -> int:
    binary = runner.resolve_binary(settings.gwscli_path())
    listed = accounts.list_accounts(settings.include_system())
    if not listed:
        print("No accounts. Add one with: hermes gwscli login <name>")
        return 0
    for account in listed:
        status = tools.account_status(settings, binary, account, refresh=True) if binary else {}
        mark = "*" if account.is_default else " "
        email = status.get("email") or account.email or "(email unknown)"
        signed = {True: "signed in", False: "signed out"}.get(status.get("signed_in"), "status unknown")
        access = ", ".join(f"{k}:{v}" for k, v in (status.get("access") or {}).items())
        print(f"{mark} {account.alias:<16} {email:<36} {signed}{'  ' + access if access else ''}")
    if not binary:
        print(tools.INSTALL_HINT, file=sys.stderr)
    return 0


def _cmd_status(args: argparse.Namespace, settings: "tools.Settings") -> int:
    binary = _need_binary(settings)
    if not binary:
        return 1
    account = accounts.resolve(args.alias or None, settings.include_system())
    result = runner.run(binary, ["auth", "status"], env=_env_for(settings, account), timeout=settings.timeout())
    print(f"Account: {account.describe()}")
    print((result.stdout or "") + (result.stderr or ""))
    return 0 if result.ok else 1


def _cmd_default(args: argparse.Namespace, settings: "tools.Settings") -> int:
    accounts.set_default(args.alias, settings.include_system())
    print(f"Default account: {accounts.validate_alias(args.alias)}")
    return 0


def _cmd_logout(args: argparse.Namespace, settings: "tools.Settings") -> int:
    alias = accounts.validate_alias(args.alias)
    if alias == accounts.SYSTEM_ALIAS:
        print("The system account is your own gwscli sign-in; sign it out with `gwscli auth logout`.", file=sys.stderr)
        return 1
    home = accounts.account_home(alias)
    binary = runner.resolve_binary(settings.gwscli_path())
    if binary and home.exists():
        account = accounts.Account(alias, home=home)
        result = runner.run(binary, ["auth", "logout"], env=_env_for(settings, account), timeout=settings.timeout())
        print(runner.clean_error(result.stderr, result.stdout) if not result.ok else f"Signed '{alias}' out.")
    if home.exists():
        answer = "y" if args.yes else input(f"Delete {home} (this account's sign-in files)? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Kept the folder and the account entry.")
            return 0
        shutil.rmtree(home)
    accounts.remove_account(alias)
    tools.clear_caches()
    print(f"Removed account '{alias}'.")
    return 0


def _cmd_where(args: argparse.Namespace, settings: "tools.Settings") -> int:
    print(f"Plugin data:   {accounts.data_dir()}")
    print(f"Accounts:      {accounts.accounts_root()}")
    print(f"Upload folder: {settings.files_dir()}")
    print(f"System store:  {accounts.system_store_dir()} (read in place, never changed by this plugin)")
    print(f"gwscli:        {runner.resolve_binary(settings.gwscli_path()) or 'not found'}")
    return 0
