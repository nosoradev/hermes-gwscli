"""gwscli-workspace: several Google accounts in Hermes through Google's official gwscli.

``register(ctx)`` only wires things up; it never starts gwscli (Hermes gives it 10 seconds).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Module files carry a gw_ prefix so none can shadow a Hermes top-level package
# (tools, approval, cli) when the plugin folder is on sys.path.
from . import gw_accounts as accounts  # noqa: F401  (re-exported for tests and callers)
from . import gw_approval as approval
from . import gw_cli as cli
from . import gw_policy as policy  # noqa: F401
from . import gw_runner as runner  # noqa: F401
from . import gw_tools as tools

__all__ = ["register"]

_SKILL_DIR = Path(__file__).resolve().parent / "skills" / "workspace"


def _slash_handler(settings: tools.Settings):
    def handle(raw_args: str = "", **_: Any) -> str:
        handlers = tools.make_handlers(settings)
        refresh = (raw_args or "").strip().lower() in {"refresh", "status"}
        data = json.loads(handlers["gwscli_accounts"]({"refresh": refresh}))
        rows = data.get("accounts") or []
        if not rows:
            return data.get("hint") or data.get("warning") or "No Google accounts set up."
        lines = ["Google accounts (gwscli):"]
        for row in rows:
            mark = "*" if row.get("default") else "-"
            signed = {True: "signed in", False: "signed out"}.get(row.get("signed_in"), "status unknown")
            access = ", ".join(f"{k} {v}" for k, v in (row.get("access") or {}).items())
            email = row.get("email") or "email unknown"
            lines.append(f"{mark} {row['account']} ({email}): {signed}" + (f"; {access}" if access else ""))
        lines.append("Add one in a terminal: hermes gwscli login <name> [services...]")
        if data.get("warning"):
            lines.append(data["warning"])
        return "\n".join(lines)

    return handle


def register(ctx: Any) -> None:
    settings = tools.Settings(ctx)
    tools.register_tools(ctx, settings)
    ctx.register_hook("pre_tool_call", approval.make_hook(settings.include_system))
    ctx.register_cli_command(
        name="gwscli",
        help="Manage the Google accounts the gwscli-workspace plugin uses",
        setup_fn=cli.register_cli,
        handler_fn=cli.make_dispatch(settings),
        description="Sign Google accounts in and out for gwscli-workspace (one isolated gwscli sign-in per account).",
    )
    ctx.register_command(
        "gwscli", _slash_handler(settings),
        description="List the Google accounts available to gwscli-workspace",
        args_hint="[refresh]",
    )
    skill = _SKILL_DIR / "SKILL.md"
    if skill.is_file():
        ctx.register_skill(
            "workspace", skill,
            description="Use several Google Workspace accounts (Gmail, Calendar, Drive, Docs, Sheets, Slides, Chat, Tasks) through gwscli.",
        )
