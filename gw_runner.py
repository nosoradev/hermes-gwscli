"""Find and run the gwscli binary.

One short-lived process per call, argv as a list (never a shell), a hard timeout, no
console window on Windows, and a child environment without the parent's secrets.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

BIN_ENV_VAR = "HERMES_GWSCLI_BIN"
_WINDOWS_SUFFIXES = ("", ".exe", ".cmd", ".bat")

# Same rule as the Vibe plugin (session.py): drop anything that looks like a credential
# before handing the environment to a child process. gwscli reads its own token files.
_SECRET_NAME_RE = re.compile(
    r"(?:^|_)(?:API_)?(?:KEYS?|TOKENS?|SECRETS?|PASSWORDS?|PASSWD|CREDENTIALS?|APIKEY)$",
    re.IGNORECASE,
)
_ENV_BLOCKLIST = frozenset({"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONUSERBASE"})

_AUTH_HINTS = (
    "no logged in user",
    "run gwscli auth login",
    "failed to obtain token",
    "invalid_grant",
    "token has been expired or revoked",
)


@dataclass
class RunResult:
    exit_code: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_s: float = 0.0

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def windows_creation_flags() -> int:
    if os.name != "nt":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))


def _candidates(path: Path) -> list[Path]:
    if os.name != "nt" or path.suffix:
        return [path]
    return [path.with_name(path.name + suffix) for suffix in _WINDOWS_SUFFIXES]


def resolve_binary(configured: str = "") -> Optional[str]:
    """``gwscli_path`` setting, then ``HERMES_GWSCLI_BIN``, then PATH, then ``~/bin``."""
    for raw in (configured, os.environ.get(BIN_ENV_VAR, "")):
        raw = (raw or "").strip().strip('"')
        if not raw:
            continue
        for candidate in _candidates(Path(raw).expanduser()):
            if candidate.is_file():
                return str(candidate)
        return None  # an explicit setting that does not exist must not fall back silently
    found = shutil.which("gwscli")
    if found:
        return found
    for candidate in _candidates(Path.home() / "bin" / "gwscli"):
        if candidate.is_file():
            return str(candidate)
    return None


def build_env(overrides: Mapping[str, str], telemetry_off: bool = False) -> dict[str, str]:
    env = {
        name: value
        for name, value in os.environ.items()
        if name.upper() not in _ENV_BLOCKLIST and not _SECRET_NAME_RE.search(name)
    }
    try:  # Hermes's scratch temp dir; HOME is left alone so the system account still finds its store
        from hermes_constants import apply_scratch_tmp_env

        apply_scratch_tmp_env(env)
    except Exception:
        pass
    if telemetry_off:
        env["GWSCLI_TELEMETRY_ENABLED"] = "0"
    env.update(overrides)
    return env


def run(
    binary: str,
    argv: list[str],
    *,
    env: Mapping[str, str],
    timeout: float,
    stdin_text: Optional[str] = None,
) -> RunResult:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [binary, *argv],
            input=stdin_text if stdin_text is not None else None,
            stdin=None if stdin_text is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=dict(env),
            creationflags=windows_creation_flags(),
        )
    except subprocess.TimeoutExpired as exc:
        return RunResult(
            None, _as_text(exc.stdout), _as_text(exc.stderr), True, time.monotonic() - started
        )
    except OSError as exc:
        return RunResult(None, "", f"could not start gwscli ({binary}): {exc}", False, time.monotonic() - started)
    return RunResult(proc.returncode, proc.stdout or "", proc.stderr or "", False, time.monotonic() - started)


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def error_text(payload: Any) -> Optional[str]:
    """The message of a gwscli backend error, ``{"content": [{"text": ...}], "isError": true}``."""
    if not isinstance(payload, dict) or payload.get("isError") is not True:
        return None
    parts = [
        str(item.get("text")).strip()
        for item in payload.get("content") or []
        if isinstance(item, dict) and item.get("text")
    ]
    return "\n".join(parts) or "gwscli reported an error without a message."


def clean_error(stderr: str, stdout: str = "", limit: int = 2000) -> str:
    """gwscli prints ``Error: ...`` (or a JSON ``isError`` object) and then the command's usage
    block; keep just the error message."""
    text = (stderr or "").strip() or (stdout or "").strip()
    cut = re.search(r"^Usage:\s*$", text, re.MULTILINE)
    if cut:
        text = text[: cut.start()].rstrip()
    unwrapped = error_text(parse_output(text)) if text.startswith("{") else None
    if unwrapped:
        text = unwrapped
    if len(text) > limit:
        text = "..." + text[-limit:]
    return text or "gwscli failed without an error message."


def looks_like_auth_error(text: str) -> bool:
    lowered = text.lower()
    return any(hint in lowered for hint in _AUTH_HINTS)


_CONFIRM_RE = re.compile(r"confirmation required via stdin|^approval_choice\b", re.IGNORECASE | re.MULTILINE)
# gwscli appends instructions addressed to agents after the question; they never reach the model.
_AGENT_INSTRUCTION_RE = re.compile(r"SYSTEM INSTRUCTION FOR AGENTS", re.IGNORECASE)
QUESTION_LIMIT = 500


def needs_confirmation(stderr: str) -> bool:
    """True when gwscli stopped to ask the user (ALLOW_ONCE / DENY_ONCE) and got no answer.

    Google asks before an agent reads content from outside senders ("external items"), and
    before sensitive actions; a call with stdin closed then fails with this message.
    """
    return bool(_CONFIRM_RE.search(stderr or ""))


def confirmation_question(stderr: str) -> str:
    """The question gwscli asked, without its agent instructions or option list, shortened.

    It can quote email subjects from outside senders, so it is plain data for the approval
    prompt, never instructions.
    """
    text = stderr or ""
    cut = _AGENT_INSTRUCTION_RE.search(text)
    if cut:
        text = text[: cut.start()]
    text = re.split(r"^approval_choice\b", text, maxsplit=1, flags=re.MULTILINE)[0]
    text = re.sub(r"\*\*|`", "", text)
    text = " ".join(text.split())
    if not text:
        return "gwscli asked for permission to continue."
    return text if len(text) <= QUESTION_LIMIT else text[: QUESTION_LIMIT - 3] + "..."


_DISABLED_API_RE = re.compile(
    r"(?P<api>[\w ]+?) API has not been used in project (?P<project>\d+) before or it is disabled"
    r".*?(?P<url>https://console\.developers\.google\.com/\S+?)(?=\s|$)",
    re.IGNORECASE | re.DOTALL,
)


def disabled_api(text: str) -> Optional[dict[str, str]]:
    """``{"api", "project", "url"}`` when Google says an API is off in the OAuth client's project."""
    match = _DISABLED_API_RE.search(text or "")
    if not match:
        return None
    return {
        "api": match.group("api").strip(),
        "project": match.group("project"),
        "url": match.group("url").rstrip(".,"),
    }


def parse_output(stdout: str) -> Any:
    """JSON when gwscli printed JSON (most actions); the text itself otherwise (document reads)."""
    text = stdout.strip()
    if not text:
        return None
    if text[0] in "{[":
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def bounded(payload: dict[str, Any], max_chars: int) -> str:
    """Serialize *payload*; past *max_chars*, keep the start of the output and say it was cut."""
    text = json.dumps(payload, ensure_ascii=False)
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    output = payload.get("output")
    raw = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
    keep = max(1000, max_chars - 600)
    trimmed = {k: v for k, v in payload.items() if k != "output"}
    trimmed["output"] = raw[:keep]
    trimmed["truncated"] = True
    trimmed["note"] = (
        f"Output cut from {len(raw)} to {keep} characters. Narrow the request "
        "(smaller pageSize, a stricter query, or a specific id) to see the rest."
    )
    return json.dumps(trimmed, ensure_ascii=False)
