"""The four agent tools: gwscli_accounts, gwscli_help, gwscli_run and gwscli_fanout."""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from . import gw_accounts as accounts
from . import gw_approval as approval
from . import gw_policy as policy
from . import gw_runner as runner

TOOLSET = "gwscli"
TOOL_RUN = "gwscli_run"
TOOL_FANOUT = "gwscli_fanout"
EMOJI = "\U0001f4e7"  # 📧
STATUS_TTL_S = 300.0
HELP_TTL_S = 3600.0
INSTALL_HINT = (
    "gwscli was not found. Install Google's Workspace CLI "
    "(https://developers.google.com/workspace/guides/workspace-cli), put it on PATH, or set "
    "the plugin's gwscli_path setting or HERMES_GWSCLI_BIN."
)

# Scope fragment -> gwscli service (for the per-account access summary).
_SCOPE_SERVICES = (
    ("gmail", "gmail"), ("calendar", "calendar"), ("drive", "drive"), ("documents", "docs"),
    ("spreadsheets", "sheets"), ("presentations", "slides"), ("chat", "chat"),
    ("contacts", "people"), ("directory", "people"), ("tasks", "tasks"),
)
_READONLY_SCOPE_RE = re.compile(r"\.(readonly|metadata\.readonly|metadata|freebusy)$")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class Settings:
    """Plugin settings, read at call time so `hermes plugins config` changes apply at once."""

    def __init__(self, ctx: Any):
        self._ctx = ctx

    def _get(self, key: str, default: Any) -> Any:
        try:
            value = self._ctx.get_config(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _int(self, key: str, default: int, low: int, high: int) -> int:
        try:
            return max(low, min(high, int(self._get(key, default))))
        except (TypeError, ValueError):
            return default

    def gwscli_path(self) -> str:
        return str(self._get("gwscli_path", "") or "")

    def include_system(self) -> bool:
        value = self._get("include_system_account", True)
        if isinstance(value, str):
            return value.strip().lower() not in {"0", "false", "no", "off"}
        return bool(value)

    def files_dir(self) -> Path:
        configured = str(self._get("files_dir", "") or "").strip()
        if configured:
            path = Path(configured).expanduser()
            path.mkdir(parents=True, exist_ok=True)
            return path
        return accounts.default_files_dir()

    def timeout(self) -> int:
        return self._int("timeout_seconds", 60, 5, 600)

    def max_output_chars(self) -> int:
        return self._int("max_output_chars", 60000, 2000, 1_000_000)

    def fanout_workers(self) -> int:
        return self._int("fanout_workers", 4, 1, 16)

    def telemetry_off(self) -> bool:
        # Opt-in: gwscli's usage reporting is turned off unless the user chose "inherit".
        return str(self._get("telemetry", "off")).strip().lower() != "inherit"


def _error(message: str, **extra: Any) -> str:
    return json.dumps({"error": message, **extra}, ensure_ascii=False)


class _TTLCache:
    def __init__(self) -> None:
        self._data: dict[Any, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any:
        with self._lock:
            hit = self._data.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
            self._data.pop(key, None)
            return None

    def put(self, key: Any, value: Any, ttl: float) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + ttl, value)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


_status_cache = _TTLCache()
_help_cache = _TTLCache()


def clear_caches() -> None:
    _status_cache.clear()
    _help_cache.clear()


# ─── Shared plumbing ──────────────────────────────────────────────────────────


def _binary(settings: Settings) -> Optional[str]:
    return runner.resolve_binary(settings.gwscli_path())


def _run_for(settings: Settings, binary: str, account: accounts.Account, argv: list[str],
             stdin_text: Optional[str] = None) -> runner.RunResult:
    env = runner.build_env(accounts.env_overrides(account), settings.telemetry_off())
    return runner.run(binary, argv, env=env, timeout=settings.timeout(), stdin_text=stdin_text)


def parse_status(text: str) -> dict[str, Any]:
    """Summarize ``gwscli auth status``: signed in, email (when gwscli can read it), access."""
    if "no logged in user" in text.lower():
        return {"signed_in": False}
    scopes = re.findall(r"https://www\.googleapis\.com/auth/([\w.]+)", text)
    if not scopes:
        return {"signed_in": None, "detail": runner.clean_error(text, limit=300)}
    services: dict[str, str] = {}
    for scope in scopes:
        for fragment, service in _SCOPE_SERVICES:
            if scope.startswith(fragment):
                level = "read" if _READONLY_SCOPE_RE.search(scope) else "read-write"
                if services.get(service) != "read-write":
                    services[service] = level
                break
    info: dict[str, Any] = {"signed_in": True, "access": dict(sorted(services.items()))}
    after = text.split("Logged in as", 1)
    if len(after) == 2:
        match = _EMAIL_RE.search(after[1])
        if match:
            info["email"] = match.group(0)
    return info


def account_status(settings: Settings, binary: str, account: accounts.Account,
                   refresh: bool = False) -> dict[str, Any]:
    key = (account.alias, str(account.home))
    if not refresh:
        cached = _status_cache.get(key)
        if cached is not None:
            return cached
    result = _run_for(settings, binary, account, ["auth", "status"])
    if result.timed_out:
        return {"signed_in": None, "detail": "gwscli auth status timed out"}
    info = parse_status(f"{result.stdout}\n{result.stderr}")
    if info.get("email") and not account.email:
        try:
            accounts.set_email(account.alias, info["email"])
        except Exception:
            pass
    _status_cache.put(key, info, STATUS_TTL_S)
    return info


def _auth_hint(account: accounts.Account, service: str) -> str:
    return (
        f"Account '{account.alias}' is not signed in for {service}. Ask the user to run "
        f"`hermes gwscli login {account.alias} {service}` in a terminal, then try again."
    )


def _base(account: accounts.Account) -> dict[str, Any]:
    base: dict[str, Any] = {"account": account.alias}
    if account.email:
        base["email"] = account.email
    return base


def _asked(result: runner.RunResult) -> bool:
    return not result.ok and not result.timed_out and runner.needs_confirmation(result.stderr)


def _needs_confirmation(account: accounts.Account, service: str, action: str, tool: str) -> dict[str, Any]:
    # gwscli's question is kept for the approval prompt only: it quotes subjects from
    # outside senders, which the user has not agreed to share and which may carry injected text.
    retry = (
        f"call {tool} again with exactly the same arguments plus \"confirm_external\": true"
        + ("" if tool == TOOL_RUN else f" (you may limit \"accounts\" to [\"{account.alias}\"])")
    )
    return {
        **_base(account),
        "needs_confirmation": True,
        "error": (
            f"gwscli needs the user's OK before {service}.{action} on account '{account.alias}': "
            "the result includes content from senders outside the organization, which Google "
            f"protects. To ask the user, {retry}; Hermes will show them gwscli's question. If "
            "they decline, do not try another way (such as a different query or view)."
        ),
    }


def _execute(settings: Settings, binary: str, account: accounts.Account, service: str,
             action: str, flag_args: Any, flags: list[str], stdin_text: Optional[str],
             tool: str = "gwscli_run") -> dict[str, Any]:
    """Run one action. A read that stops at gwscli's confirmation prompt (stdin closed) comes
    back as ``needs_confirmation``; its question is kept for the approval hook."""
    result = _run_for(settings, binary, account, [service, action, *flags], stdin_text)
    if stdin_text is None and _asked(result):
        approval.remember_question(
            approval.question_key(account.alias, service, action, flag_args),
            runner.confirmation_question(result.stderr),
        )
        return _needs_confirmation(account, service, action, tool)
    return _interpret(settings, account, service, action, result)


def _interpret(settings: Settings, account: accounts.Account, service: str, action: str,
               result: runner.RunResult) -> dict[str, Any]:
    base = _base(account)
    if _asked(result):  # asked again after an answer, or a write whose prompt was not answered
        return {**base, "error": (
            f"gwscli {service}.{action} asked for confirmation that this tool could not give. "
            "Tell the user; do not retry it another way."
        )}
    if result.timed_out:
        return {**base, "error": f"gwscli {service} {action} timed out after {settings.timeout()}s."}
    output = runner.parse_output(result.stdout) if result.ok else None
    backend_error = runner.error_text(output)
    if result.ok and backend_error is None:
        return {**base, "output": output}
    detail = backend_error or runner.clean_error(result.stderr, result.stdout)
    if runner.looks_like_auth_error(detail):
        return {**base, "error": _auth_hint(account, service), "detail": detail}
    api = runner.disabled_api(detail)
    if api:
        return {
            **base,
            "error": (
                f"The {api['api']} API is turned off in Google Cloud project {api['project']}, which "
                f"account '{account.alias}' signs in through. Ask the user to enable it at {api['url']} "
                "(it can take a few minutes to apply), then try again."
            ),
            "enable_url": api["url"],
        }
    code = f"code {result.exit_code}" if result.exit_code is not None else "an error"
    return {**base, "error": f"gwscli {service} {action} failed ({code})", "detail": detail}


# ─── Handlers ─────────────────────────────────────────────────────────────────


def make_handlers(settings: Settings) -> dict[str, Callable[..., str]]:

    def gwscli_accounts(args: dict, **_: Any) -> str:
        binary = _binary(settings)
        try:
            listed = accounts.list_accounts(settings.include_system())
        except accounts.AccountError as exc:
            return _error(str(exc))
        refresh = bool((args or {}).get("refresh"))
        rows = []
        for account in listed:
            row: dict[str, Any] = {
                "account": account.alias,
                "email": account.email or None,
                "default": account.is_default,
                "kind": "system" if account.is_system else "isolated",
            }
            if binary:
                status = account_status(settings, binary, account, refresh)
                row.update(status)
                if status.get("email"):
                    row["email"] = status["email"]
            rows.append(row)
        payload: dict[str, Any] = {"accounts": rows}
        if not binary:
            payload["warning"] = INSTALL_HINT
        if not rows:
            payload["hint"] = "No account yet: ask the user to run `hermes gwscli login <name>` in a terminal."
        return json.dumps(payload, ensure_ascii=False)

    def gwscli_help(args: dict, **_: Any) -> str:
        args = args or {}
        binary = _binary(settings)
        if not binary:
            return _error(INSTALL_HINT)
        argv: list[str] = []
        service, action = args.get("service"), args.get("action")
        try:
            if service:
                policy.validate_command(service, action or "x")
                argv.append(service)
            if action:
                if not service:
                    return _error("Give 'service' together with 'action'.")
                argv.append(action)
        except policy.PolicyError as exc:
            return _error(str(exc))
        want_schema = bool(args.get("schema"))
        if want_schema and not action:
            return _error("'schema' needs both 'service' and 'action'.")
        argv.append("--schema" if want_schema else "--help")
        key = tuple(argv)
        cached = _help_cache.get(key)
        if cached is not None:
            return cached
        account = accounts.Account(accounts.SYSTEM_ALIAS)  # help needs no sign-in
        result = _run_for(settings, binary, account, argv)
        if result.timed_out:
            return _error("gwscli help timed out.")
        if not result.ok:
            return _error(runner.clean_error(result.stderr, result.stdout))
        text = (result.stdout or "").strip() or (result.stderr or "").strip()
        payload = {"command": " ".join(["gwscli", *argv]), "output": runner.parse_output(text) if want_schema else text}
        out = runner.bounded(payload, settings.max_output_chars())
        _help_cache.put(key, out, HELP_TTL_S)
        return out

    def gwscli_run(args: dict, task_id: str = "", **_: Any) -> str:
        args = args if isinstance(args, dict) else {}
        binary = _binary(settings)
        if not binary:
            return _error(INSTALL_HINT)
        try:
            service, action = policy.validate_command(args.get("service"), args.get("action"))
            account = accounts.resolve(args.get("account"), settings.include_system())
            flags = policy.build_flags(args.get("args"), settings.files_dir())
        except (policy.PolicyError, accounts.AccountError) as exc:
            return _error(str(exc))
        is_read = policy.is_read(service, action)
        approved = (not is_read) or args.get(approval.CONFIRM_FLAG) is True
        if approved and not approval.consume(task_id, args):
            what = ("changes data" if not is_read else "was sent with confirm_external")
            return _error(
                f"{service}.{action} {what} and needs the user's approval, which this call did "
                "not get through Hermes' approval prompt. Do not retry by another route; ask "
                "the user how to proceed."
            )
        payload = _execute(settings, binary, account, service, action, args.get("args"), flags,
                           "ALLOW_ONCE\n" if approved else None, TOOL_RUN)
        payload = {"command": f"{service}.{action}", **payload}
        return runner.bounded(payload, settings.max_output_chars())

    def gwscli_fanout(args: dict, task_id: str = "", **_: Any) -> str:
        args = args if isinstance(args, dict) else {}
        binary = _binary(settings)
        if not binary:
            return _error(INSTALL_HINT)
        try:
            service, action = policy.validate_command(args.get("service"), args.get("action"))
            if not policy.is_read(service, action):
                return _error(
                    f"gwscli_fanout runs read actions only, and {service}.{action} is not one. "
                    "Use gwscli_run with one account for changes."
                )
            include_system = settings.include_system()
            wanted = args.get("accounts")
            if wanted:
                if not isinstance(wanted, list):
                    return _error("'accounts' must be a list of account names.")
                targets = []
                for name in wanted:
                    account = accounts.resolve(str(name), include_system)
                    if account.alias not in {t.alias for t in targets}:
                        targets.append(account)
            else:
                targets = accounts.list_accounts(include_system)
            if not targets:
                return _error("No Google account is set up. Ask the user to run `hermes gwscli login <name>`.")
            flags = policy.build_flags(args.get("args"), settings.files_dir())
        except (policy.PolicyError, accounts.AccountError) as exc:
            return _error(str(exc))
        approved = args.get(approval.CONFIRM_FLAG) is True
        if approved and not approval.consume(task_id, args):
            return _error(
                "This call was sent with confirm_external but did not get the user's approval "
                "through Hermes' approval prompt. Do not retry by another route; ask the user."
            )
        stdin_text = "ALLOW_ONCE\n" if approved else None

        def one(account: accounts.Account) -> dict[str, Any]:
            return _execute(settings, binary, account, service, action, args.get("args"), flags,
                            stdin_text, TOOL_FANOUT)

        with ThreadPoolExecutor(max_workers=min(settings.fanout_workers(), len(targets))) as pool:
            results = list(pool.map(one, targets))
        budget = max(1000, settings.max_output_chars() // len(results))
        merged: dict[str, Any] = {}
        for result in results:
            alias = result.pop("account")
            merged[alias] = json.loads(runner.bounded(result, budget))
        return json.dumps({"command": f"{service}.{action}", "results": merged}, ensure_ascii=False)

    return {
        "gwscli_accounts": gwscli_accounts,
        "gwscli_help": gwscli_help,
        "gwscli_run": gwscli_run,
        "gwscli_fanout": gwscli_fanout,
    }


# ─── Schemas ──────────────────────────────────────────────────────────────────

_CONFIRM_SCHEMA = {
    "type": "boolean",
    "description": (
        "Set to true ONLY when repeating a call whose result said needs_confirmation, with every "
        "other argument unchanged. Hermes then shows the user gwscli's question and runs the "
        "call only if they allow it. Never set it on a first try."
    ),
}

_ARGS_SCHEMA = {
    "type": "object",
    "description": (
        "gwscli flags as an object, without the leading dashes, exactly as gwscli_help lists "
        "them, e.g. {\"query\": \"is:unread newer_than:1d\", \"pageSize\": 20}. Lists become "
        "repeated flags (e.g. \"to\": [\"a@x.com\", \"b@y.com\"]). Never include oauth_token."
    ),
    "additionalProperties": True,
}

DESCRIPTIONS = {
    "gwscli_accounts": (
        "List the user's Google accounts available through gwscli: name, email, which one is the "
        "default, whether it is signed in, and which services it can read or write. Call this "
        "first when the user mentions Gmail, Calendar, Drive, Docs, Sheets, Slides, Chat, "
        "Contacts or Tasks, or a specific account (work, personal, an email address)."
    ),
    "gwscli_help": (
        "Show gwscli's own help: with no arguments the services, with 'service' its actions, with "
        "'service' and 'action' that action's flags, and with schema=true the JSON shape it "
        "returns. Use it before an action whose flags you are not sure of. Needs no account."
    ),
    "gwscli_run": (
        "Run one gwscli action (e.g. gmail search_threads, calendar list_events, drive "
        "search_files) on one Google account. 'account' is an account name or email from "
        "gwscli_accounts; leave it out for the default account. Reads run directly. Anything "
        "that changes data (send, reply, create, update, share, trash, delete, label) asks the "
        "user for approval first; if the user has several accounts and did not say which one "
        "to change, ask them before calling. Google may also require the user's OK before an "
        "agent reads mail from outside senders: the result then says needs_confirmation, and "
        "you repeat the same call with confirm_external: true so Hermes can ask them."
    ),
    "gwscli_fanout": (
        "Run the same READ-ONLY gwscli action on several Google accounts at once and get one "
        "result per account, e.g. unread mail across all inboxes or today's events across all "
        "calendars. 'accounts' limits it to some accounts; leave it out for all of them. "
        "Writes are refused: use gwscli_run for those. An account whose result says "
        "needs_confirmation can be retried with confirm_external: true (and 'accounts' "
        "limited to it), which asks the user first."
    ),
}

SCHEMAS: dict[str, dict[str, Any]] = {
    "gwscli_accounts": {
        "type": "object",
        "properties": {
            "refresh": {
                "type": "boolean",
                "description": "Check sign-in status now instead of using the 5-minute cache.",
            },
        },
    },
    "gwscli_help": {
        "type": "object",
        "properties": {
            "service": {"type": "string", "description": "e.g. gmail, calendar, drive, docs, sheets, slides, chat, people, tasks"},
            "action": {"type": "string", "description": "e.g. search_threads (needs 'service')"},
            "schema": {"type": "boolean", "description": "Return the action's output JSON schema instead of its flags."},
        },
    },
    "gwscli_run": {
        "type": "object",
        "properties": {
            "account": {"type": "string", "description": "Account name or email; omit for the default account."},
            "service": {"type": "string", "description": "gwscli service, e.g. gmail"},
            "action": {"type": "string", "description": "gwscli action, e.g. search_threads"},
            "args": _ARGS_SCHEMA,
            "confirm_external": _CONFIRM_SCHEMA,
        },
        "required": ["service", "action"],
    },
    "gwscli_fanout": {
        "type": "object",
        "properties": {
            "service": {"type": "string", "description": "gwscli service, e.g. gmail"},
            "action": {"type": "string", "description": "A read action, e.g. search_threads or list_events"},
            "args": _ARGS_SCHEMA,
            "accounts": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Account names or emails; omit for every account.",
            },
            "confirm_external": _CONFIRM_SCHEMA,
        },
        "required": ["service", "action"],
    },
}


def register_tools(ctx: Any, settings: Settings) -> None:
    handlers = make_handlers(settings)
    checked: dict[str, Any] = {"at": None, "ok": False}

    def available() -> bool:
        # "Never checked" is None, not 0.0: time.monotonic() can be under 60 s on a machine
        # that just booted, which would otherwise keep the tools hidden for that first minute.
        now = time.monotonic()
        if checked["at"] is None or now - checked["at"] > 60:
            checked["ok"] = _binary(settings) is not None
            checked["at"] = now
        return bool(checked["ok"])

    for name, handler in handlers.items():
        description = DESCRIPTIONS[name]
        ctx.register_tool(
            name=name,
            toolset=TOOLSET,
            schema={"name": name, "description": description, "parameters": SCHEMAS[name]},
            handler=handler,
            check_fn=available,
            description=description,
            emoji=EMOJI,
        )
