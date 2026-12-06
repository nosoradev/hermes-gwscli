"""What the model may ask gwscli to do, and how its arguments become flags.

* ``READ_ACTIONS`` lists the actions known to only read. **Anything else is a write**,
  including actions a newer gwscli adds, so a new action fails closed: it needs approval.
* Flags are built as separate argv items of the form ``--key=value``, so a value can
  never turn into another flag. Global and meta flags (``--oauth_token``, ``--help``,
  ``--schema``) are refused.
* Flags that make gwscli read a local file (Drive ``filePath``, mail ``attachments`` given
  as paths) must point inside the configured files folder.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
FLAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")

# Global and meta flags the model must never set: --oauth_token would bypass the account's
# own sign-in, --help/--schema/--show-scopes change what the call does (gwscli_help covers them).
RESERVED_FLAGS = frozenset({"oauth_token", "oauthtoken", "help", "h", "schema", "show_scopes", "showscopes"})

# Flags whose value is a local path gwscli reads.
PATH_FLAGS = frozenset({"filePath", "destinationPath"})
# Array flags whose items may be local file paths (format not documented by gwscli).
ATTACHMENT_FLAGS = frozenset({"attachments", "addedAttachments"})

READ_ACTIONS: dict[str, frozenset[str]] = {
    "calendar": frozenset({"get_event", "list_calendars", "list_events", "search_events", "suggest_time"}),
    "chat": frozenset({
        "get_notification_settings", "list_memberships", "list_messages",
        "search_conversations", "search_messages",
    }),
    "docs": frozenset({"read_doc"}),
    "drive": frozenset({
        "download_file_content", "get_file_metadata", "get_file_permissions",
        "get_shared_drive_metadata", "list_file_revisions", "list_recent_files",
        "list_shared_drives", "read_file_content", "search_files",
    }),
    "gmail": frozenset({
        "get_draft", "get_message", "get_thread", "list_drafts", "list_filters",
        "list_labels", "search_threads",
    }),
    "people": frozenset({"get_user_profile", "search_contacts", "search_directory_people"}),
    "sheets": frozenset({"get_spreadsheet", "get_values"}),
    "slides": frozenset({"read_presentation", "read_slide_page", "read_slide_page_thumbnail"}),
    "tasks": frozenset({"get_task", "list_task_lists", "list_tasks"}),
}

# Utility command groups the agent must not reach through gwscli_run (sign-in is terminal-only).
BLOCKED_SERVICES = frozenset({"auth", "logging", "skills", "help", "completion", "privacy", "terms", "version"})

# Argument keys worth showing in an approval prompt, in display order.
SUMMARY_KEYS = (
    "to", "cc", "bcc", "subject", "messageId", "threadId", "draftId", "replyAll",
    "summary", "startTime", "endTime", "attendees", "attendeeEmails", "addedAttendees",
    "addedAttendeeEmails", "eventId", "calendarId", "fileId", "title", "filePath",
    "emailAddress", "role", "type", "spreadsheetId", "range", "documentId",
    "presentationId", "conversationId", "messageText", "taskListId", "taskId", "name",
    "attachments",
)


class PolicyError(ValueError):
    """A refused call; the message is safe to show the model."""


def validate_command(service: Any, action: Any) -> tuple[str, str]:
    if not isinstance(service, str) or not NAME_RE.fullmatch(service):
        raise PolicyError(f"Invalid service {service!r}: use a gwscli service name such as 'gmail'.")
    if not isinstance(action, str) or not NAME_RE.fullmatch(action):
        raise PolicyError(f"Invalid action {action!r}: use a gwscli action name such as 'search_threads'.")
    if service in BLOCKED_SERVICES:
        raise PolicyError(
            f"'{service}' is a gwscli utility command, not a Workspace service. Sign-in and setup "
            "happen in the user's terminal with `hermes gwscli login <account>`."
        )
    return service, action


def is_read(service: str, action: str) -> bool:
    return action in READ_ACTIONS.get(service, frozenset())


def _confine(value: str, files_dir: Path, flag: str) -> str:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = files_dir / candidate
    resolved = candidate.resolve()
    root = files_dir.resolve()
    if resolved != root and root not in resolved.parents:
        raise PolicyError(
            f"--{flag} must be a file inside the upload folder {root} (got {value!r}). "
            "Ask the user to copy the file there first."
        )
    return str(resolved)


def _looks_like_local_path(value: str) -> bool:
    text = value.strip()
    if not text or text[0] in "{[":
        return False
    return not re.match(r"^[a-z][a-z0-9+.-]*://", text, re.IGNORECASE)


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def build_flags(args: Any, files_dir: Path) -> list[str]:
    """Turn ``{"query": "is:unread", "to": ["a@x.com"]}`` into ``["--query=is:unread", "--to=a@x.com"]``.

    Lists become one repeated flag per item (cobra ``stringArray``); objects are sent as JSON.
    """
    if args is None:
        return []
    if not isinstance(args, dict):
        raise PolicyError("'args' must be an object mapping gwscli flag names to values.")
    flags: list[str] = []
    for key, value in args.items():
        if not isinstance(key, str):
            raise PolicyError(f"Invalid flag name {key!r}.")
        name = key[2:] if key.startswith("--") else key
        if not FLAG_RE.fullmatch(name):
            raise PolicyError(f"Invalid flag name {key!r}: use the name gwscli shows, such as 'pageSize'.")
        if name.lower().replace("-", "_") in RESERVED_FLAGS or name.lower() in RESERVED_FLAGS:
            raise PolicyError(f"--{name} is not allowed here.")
        if value is None:
            continue
        if name in PATH_FLAGS:
            if not isinstance(value, str):
                raise PolicyError(f"--{name} must be a file path string.")
            flags.append(f"--{name}={_confine(value, files_dir, name)}")
            continue
        items: Iterable[Any] = value if isinstance(value, (list, tuple)) else [value]
        for item in items:
            if name in ATTACHMENT_FLAGS and isinstance(item, str) and _looks_like_local_path(item):
                item = _confine(item, files_dir, name)
            flags.append(f"--{name}={_scalar(item)}")
    return flags


# Long free-text fields: the prompt shows their size, not their text.
BODY_KEYS = frozenset({"body", "htmlBody", "textContent", "forwardText", "content", "base64Content"})
_VALUE_LIMIT = 160


def summarize(service: str, action: str, args: Any, account_label: str) -> str:
    """The approval prompt: account, action and **every** argument.

    No argument is ever left out, so a recipient, role or filter criterion that gwscli names
    differently from ``SUMMARY_KEYS`` still shows. Those keys only come first; long values
    are shortened and free-text bodies are shown by size.
    """
    parts: list[str] = []
    if isinstance(args, dict):
        keys = [k for k in SUMMARY_KEYS if k in args]
        keys += [k for k in args if k not in keys]
        for key in keys:
            value = args[key]
            if value is None:
                continue
            if key in BODY_KEYS and isinstance(value, str):
                parts.append(f"{key}: {len(value)} chars")
                continue
            text = ", ".join(_scalar(v) for v in value) if isinstance(value, (list, tuple)) else _scalar(value)
            if len(text) > _VALUE_LIMIT:
                text = text[: _VALUE_LIMIT - 3] + "..."
            parts.append(f"{key}={text}")
    detail = "; ".join(parts) if parts else "no arguments"
    return f"Google Workspace {service}.{action} as {account_label}: {detail}"
