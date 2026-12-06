"""Human approval for anything gwscli asks the user about.

gwscli stops and asks on stdin (``ALLOW_ONCE`` / ``DENY_ONCE``) in two cases:

* before sensitive actions (send, share, trash, delete), and
* before an agent reads content from outside senders ("external items"), even on a read.

The plugin answers ``ALLOW_ONCE`` only for a call the user approved in Hermes, through the
public ``pre_tool_call`` approve directive:

1. The hook returns ``{"action": "approve", ...}`` for every ``gwscli_run`` call that is not a
   known read, and for any ``gwscli_run`` / ``gwscli_fanout`` read sent with
   ``confirm_external: true``. The model sends that flag only after a first try came back
   ``needs_confirmation``; the hook then shows the user the question gwscli asked. Hermes's
   gate fails closed (deny, timeout, no user present, gate error) and never runs the handler
   unless the user said yes.
2. The hook also leaves a one-time marker for that exact call (task id plus arguments). The
   handler consumes it before answering ``ALLOW_ONCE``. A call that reached the handler
   without passing the hook (another dispatch path, a hook error) finds no marker and is refused.

``ALLOW_TOOL_ALWAYS`` is never sent to gwscli. The approval ``rule_key`` Hermes remembers an
"always" (or "session") answer under depends on the kind of call:

* a write is keyed to the exact call (hash of its arguments), so "always" only ever covers an
  identical call, never a whole action;
* a read of external content is keyed to the account and the action
  (``gwscli_read:<alias>:<service>.<action>``). One "always" lets that read run on that account
  from then on, including in scheduled jobs: Hermes checks its permanent allowlist before it
  applies ``approvals.cron_mode``. The handler still answers ``ALLOW_ONCE`` per call.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any, Callable, Iterable, Optional

from . import gw_accounts as accounts
from . import gw_policy as policy

TOOL_NAME = "gwscli_run"
FANOUT_TOOL = "gwscli_fanout"
CONFIRM_FLAG = "confirm_external"
MARKER_TTL_S = 30 * 60
QUESTION_TTL_S = 30 * 60
GENERIC_QUESTION = "it may need to read content from senders outside your organization"

_markers: dict[str, float] = {}
_questions: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


def _call_digest(args: Any) -> str:
    canonical = json.dumps(args if isinstance(args, dict) else {}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _marker_key(task_id: Any, args: Any) -> str:
    return f"{task_id or ''}:{_call_digest(args)}"


def _prune(now: float) -> None:
    for key in [k for k, expiry in _markers.items() if expiry <= now]:
        del _markers[key]
    for key in [k for k, (expiry, _) in _questions.items() if expiry <= now]:
        del _questions[key]


def record(task_id: Any, args: Any) -> None:
    now = time.monotonic()
    with _lock:
        _prune(now)
        _markers[_marker_key(task_id, args)] = now + MARKER_TTL_S


def consume(task_id: Any, args: Any) -> bool:
    now = time.monotonic()
    with _lock:
        _prune(now)
        return _markers.pop(_marker_key(task_id, args), None) is not None


def question_key(alias: str, service: str, action: str, flag_args: Any) -> str:
    """Identifies one account's read independently of which tool or account list asked."""
    return _call_digest({"a": alias, "s": service, "x": action, "f": flag_args})


def remember_question(key: str, question: str) -> None:
    """Keep gwscli's question so the approval prompt can show it; the model never sees it."""
    now = time.monotonic()
    with _lock:
        _prune(now)
        _questions[key] = (now + QUESTION_TTL_S, question)


def recall_question(key: str) -> Optional[str]:
    with _lock:
        hit = _questions.get(key)
        return hit[1] if hit and hit[0] > time.monotonic() else None


def clear() -> None:
    with _lock:
        _markers.clear()
        _questions.clear()


def _targets(tool_name: str, args: dict, include_system: bool) -> list[accounts.Account]:
    try:
        if tool_name == TOOL_NAME:
            return [accounts.resolve(args.get("account"), include_system)]
        wanted = args.get("accounts")
        if isinstance(wanted, list) and wanted:
            return [accounts.resolve(str(name), include_system) for name in wanted]
        return accounts.list_accounts(include_system)
    except Exception:
        return []


READ_RULE_PREFIX = "gwscli_read"


def read_rule_key(service: str, action: str, targets: Iterable[accounts.Account]) -> Optional[str]:
    """Hermes allowlist grain for an external-content read: the accounts plus the action.

    ``None`` when no account resolved (the caller falls back to a per-call key). A fan-out over
    several accounts gets its own key, so adding an account later asks again.
    """
    aliases = sorted({account.alias for account in targets})
    if not aliases:
        return None
    return f"{READ_RULE_PREFIX}:{'+'.join(aliases)}:{service}.{action}"


def _read_message(service: str, action: str, args: dict, targets: list[accounts.Account],
                  fallback_label: str) -> str:
    lines = []
    for account in targets:
        question = recall_question(question_key(account.alias, service, action, args.get("args")))
        lines.append(f"{account.describe()}: {question or GENERIC_QUESTION}")
    if not lines:
        lines.append(f"{fallback_label}: {GENERIC_QUESTION}")
    message = (
        f"Google Workspace {service}.{action} wants your OK to read content gwscli protects "
        "(quoted from gwscli; subjects come from the emails themselves). " + " | ".join(lines)
    )
    if targets:
        where = ", ".join(sorted(account.alias for account in targets))
        message += (f" Choose Always to allow {service}.{action} reads on {where} from now on, "
                    "including scheduled jobs.")
    return message


def make_hook(include_system: Callable[[], bool]) -> Callable[..., Optional[dict[str, Any]]]:
    def pre_tool_call(tool_name: str = "", args: Optional[dict] = None, task_id: str = "", **_: Any):
        if tool_name not in (TOOL_NAME, FANOUT_TOOL):
            return None
        args = args if isinstance(args, dict) else {}
        try:
            service, action = policy.validate_command(args.get("service"), args.get("action"))
        except policy.PolicyError:
            return None  # the handler refuses it with the reason
        is_read = policy.is_read(service, action)
        confirm = args.get(CONFIRM_FLAG) is True
        if tool_name == FANOUT_TOOL and not (is_read and confirm):
            return None  # fan-out writes are refused by the handler; plain reads need no OK
        if tool_name == TOOL_NAME and is_read and not confirm:
            return None
        targets = _targets(tool_name, args, include_system())
        label = targets[0].describe() if len(targets) == 1 else str(args.get("account") or "default account")
        record(task_id, args)
        rule_key = None
        if is_read:
            message = _read_message(service, action, args, targets, label)
            rule_key = read_rule_key(service, action, targets)
        else:
            message = policy.summarize(service, action, args.get("args"), label)
        return {
            "action": "approve",
            "message": message,
            "rule_key": rule_key or f"{tool_name}:{_call_digest(args)[:16]}",
        }

    return pre_tool_call
