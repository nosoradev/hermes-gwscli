# gwscli-workspace

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that lets the agent use
**several Google accounts** through Google's official
[Workspace CLI, `gwscli`](https://developers.google.com/workspace/guides/workspace-cli):
Gmail, Calendar, Drive, Docs, Sheets, Slides, Chat, People and Tasks.

## Features

- **One isolated sign-in per account.** `gwscli` has no account option, so each account gets
  its own gwscli config folder. The plugin points `APPDATA`/`LOCALAPPDATA` (Windows) or
  `HOME`/`XDG_*` (Linux, macOS) at it for that account's calls. gwscli still owns and
  refreshes its own tokens; the plugin never handles them.
- **Your existing sign-in stays as it is.** It is offered as the account `system` and read in
  place, never copied or changed.
- **Cross-account reads.** `gwscli_fanout` runs one read action on every account at once:
  unread mail in every inbox, or today's events on every calendar.
- **Writes need your yes.** Any action not on the known-read list asks you through Hermes'
  approval prompt before it runs. That includes actions a newer gwscli adds. Only after that
  yes does the plugin answer gwscli's own approval prompt with `ALLOW_ONCE`. It never sends
  `ALLOW_TOOL_ALWAYS`.
- **A bundled skill** (`gwscli-workspace:workspace`) teaches the agent the workflow and Gmail
  query syntax.

| Tool | What it does |
|---|---|
| `gwscli_accounts` | Accounts, emails, the default, sign-in status, and read/write access per service |
| `gwscli_help` | gwscli's help for a service or action, or an action's output schema |
| `gwscli_run` | One action on one account (writes go through approval) |
| `gwscli_fanout` | The same read action on several accounts, one result each |

## Prerequisites

- Hermes Agent 0.23 or later.
- `gwscli` installed. On Windows:
  `iex ((New-Object Net.WebClient).DownloadString('https://dl.google.com/workspace-cli/install.ps1'))`.
  The binary must be on `PATH`, in `~/bin`, or named by the `gwscli_path` setting or
  `HERMES_GWSCLI_BIN`.
- An OAuth client of your own: a *Desktop app* client JSON downloaded from Google Cloud Console
  (APIs & Services → Credentials). Pass it with `--client-file` the first time each account
  signs in. gwscli loads it into that account's folder; the plugin never opens or copies
  credential files, including your existing gwscli sign-in's.
- **gwscli's backend APIs enabled in that client's Google Cloud project.** gwscli calls
  Google's per-product MCP APIs, for example *Gmail MCP API* (`gmailmcp.googleapis.com`) and
  *Calendar MCP API* (`calendarmcp.googleapis.com`). Until one is enabled, its calls fail and
  the plugin returns the exact enable link. It can take a few minutes after enabling. Enable
  the *People API* as well if you want account emails shown. Every account that shares the
  client uses this one project, so you enable each API once.
- If the OAuth consent screen is in **Testing** mode, add each extra Google account as a test
  user before signing it in.

## Installation

Install it as a directory plugin in each Hermes profile that should have it.

```powershell
New-Item -ItemType Junction -Path "$env:LOCALAPPDATA\hermes\plugins\gwscli-workspace" -Target "C:\path\to\hermes-gwscli"
```

```powershell
hermes plugins enable gwscli-workspace
```

```powershell
hermes plugins validate C:\path\to\hermes-gwscli
```

On Linux or macOS, link or copy the folder to `~/.hermes/plugins/gwscli-workspace` instead.

## Usage

Sign accounts in from a terminal. Each login opens a browser; choose the Google account
that this name should mean.

```powershell
hermes gwscli login work gmail calendar drive --client-file "$HOME\Downloads\client_secret.json"
```

```powershell
hermes gwscli login personal --bundle readonly --client-file "$HOME\Downloads\client_secret.json"
```

Signing the same account in again (to add services, say) keeps its client, so
`--client-file` is only needed the first time.

| Command | Effect |
|---|---|
| `hermes gwscli login <name> [targets...] [--bundle readonly] [--email E] [--client-file F]` | Sign an account in. Targets are services (`gmail`) or `"service action"` pairs; none means every service. `--client-file` is required on an account's first sign-in |
| `hermes gwscli list` | All accounts, emails, status and access (`*` marks the default) |
| `hermes gwscli status [name]` | gwscli's own `auth status` for one account |
| `hermes gwscli default <name>` | The account used when none is named |
| `hermes gwscli logout <name> [--yes]` | Revoke the account's tokens and delete its folder |
| `hermes gwscli where` | Where accounts and the upload folder live |
| `/gwscli` (in a chat) | List accounts |

Signing in an account never changes the default account. Unnamed requests keep going to
`system` (or your first account) until you run `hermes gwscli default <name>`.

`--email` is only a label. gwscli can show the signed-in email only when the People API is
enabled in your OAuth client's Google Cloud project.

Then ask Hermes in plain language: *"Anything unread from my manager in either inbox?"*,
*"What's on my work calendar tomorrow?"*, *"Draft a reply from personal saying I'll be late"*.

### Scheduled jobs

Google makes gwscli ask before an agent reads mail from outside senders, even for a plain
read. In a chat you approve that in Hermes' prompt. A cron job has no one to ask, so Hermes
refuses it (`approvals.cron_mode: deny`), unless you saved an **Always** for that read.

The saved approval covers one account and one action, such as `gmail.search_threads` on
`work`, whatever the query. To set it up:

1. In a normal chat on the same profile, ask for what the job will do (for example *"last 5
   emails on my work account"*).
2. When Hermes asks, choose **Always**. Do it for each action the job uses: reading threads
   usually needs `search_threads` and then `get_thread`.

Hermes saves each one in that profile's `config.yaml`. You can also add or remove lines there
by hand:

```yaml
command_allowlist:
  - plugin_rule:gwscli_read:work:gmail.search_threads
  - plugin_rule:gwscli_read:work:gmail.get_thread
```

A `gwscli_fanout` read gets its own entry listing the accounts, for example
`plugin_rule:gwscli_read:system+work:gmail.search_threads`. Delete a line to revoke it.

Writes are never covered: each one is approved on its own, so a cron job cannot send, share
or delete. The job does read outside senders' text without anyone watching, so keep
scheduled jobs that read mail to reading and reporting.

## Settings

Set these with `hermes plugins config gwscli-workspace`, or under
`plugins.entries.gwscli-workspace.settings` in `config.yaml`.

| Key | Default | Meaning |
|---|---|---|
| `gwscli_path` | empty | Path to gwscli. Empty searches `HERMES_GWSCLI_BIN`, `PATH`, then `~/bin` |
| `include_system_account` | `true` | Offer your existing gwscli sign-in as `system` |
| `files_dir` | plugin folder | The only folder Drive uploads and mail attachments given as paths may read from |
| `timeout_seconds` | `60` | Limit for one gwscli call |
| `max_output_chars` | `60000` | Longer results are cut, with a note |
| `fanout_workers` | `4` | Accounts queried at once by `gwscli_fanout` |
| `telemetry` | `off` | `off` sets `GWSCLI_TELEMETRY_ENABLED=0` for every call; `inherit` leaves gwscli's own usage reporting setting alone |

## What this plugin does with your data

Know these before you install it:

- **It runs a program.** Every tool call starts Google's `gwscli` binary, which you install
  yourself. The plugin starts no background processes and opens no network connections of
  its own.
- **gwscli talks to Google.** Requests go to Google's Workspace APIs on the signed-in
  account. What gwscli returns (mail, events, files, contacts) goes into the conversation,
  so it reaches your model provider like any other tool result.
- **gwscli keeps the sign-ins.** Each account's OAuth client and tokens are stored and
  refreshed by gwscli in that account's folder under
  `<hermes home>/plugin-data/gwscli-workspace/accounts/`. The plugin never reads, copies or
  writes those files.
- **Your existing gwscli sign-in is used where it is.** The `system` account runs gwscli
  against its normal folder (`%APPDATA%\gwscli` on Windows). Turn it off with
  `include_system_account: false`.
- **Local files.** The plugin writes only inside its data folder: its account list
  (`accounts.json`) and one folder per account, which `hermes gwscli logout` deletes after
  asking. Drive uploads and mail attachments given as paths must come from the upload folder.
- **Approvals.** Every write asks you first, one call at a time. A read of outside senders'
  mail asks too; if you choose **Always** for it, later chats *and scheduled jobs* make that
  read on that account without asking (see [Scheduled jobs](#scheduled-jobs)).
- **Telemetry.** The plugin reports nothing. gwscli's own usage reporting is turned off for
  every call unless you set `telemetry: inherit`.

## Security and isolation notes

- **Approval.** Every `gwscli_run` call whose action is not on the read list in
  `gw_policy.py` passes through a `pre_tool_call` hook. The hook asks for approval in Hermes,
  which fails closed: a no, a timeout, an error, or no one there to ask all block the call.
  The hook also leaves a single-use marker for that exact call. The handler refuses any write
  without one, so a call that arrives by another route cannot write. A write's "always" key
  is the hash of the exact call, so it can never cover a whole action such as "send mail".
  A read of outside senders' content is keyed by account and action instead (see
  [Scheduled jobs](#scheduled-jobs)); a "session" answer to it likewise covers that action on
  that account for the rest of the session.
- **Flags.** Arguments become separate `--key=value` argv items, so no shell is involved and
  a value cannot become a flag. `--oauth_token`, `--help` and `--schema` are refused.
- **Local files.** Drive `filePath`, and mail attachments given as paths, must point inside
  the upload folder. That stops the agent attaching arbitrary local files.
- **Environment.** Calls run without the parent's credential-like variables (`*_KEY`,
  `*_TOKEN`, `*_SECRET`, …), with no console window on Windows, and under a timeout.
- **Sign-in.** Sign-in runs only from a terminal, never from an agent session. `gwscli auth
  setup`, which wipes tokens, only ever runs inside that account's own folder, with the
  client file you named.
- **Storage.** Account data lives in `<hermes home>/plugin-data/gwscli-workspace/` and follows
  the active Hermes profile.

## Architecture

| File | Role |
|---|---|
| `__init__.py` | `register(ctx)`: the tools, the approval hook, `hermes gwscli`, `/gwscli` and the skill |
| `gw_tools.py` | Tool schemas and handlers, settings, status parsing |
| `gw_accounts.py` | Account registry (atomic JSON) and per-account environment isolation |
| `gw_policy.py` | Read allowlist, flag building, path confinement, approval summaries |
| `gw_approval.py` | The `pre_tool_call` hook and single-use approval markers |
| `gw_runner.py` | Finding and running gwscli, child environment, output parsing and truncation |
| `gw_cli.py` | `hermes gwscli` subcommands |
| `skills/workspace/SKILL.md` | Agent guidance |

Modules carry a `gw_` prefix so none can shadow a Hermes package (`tools`, `approval`, `cli`).

## Development and testing

The tests use a fake gwscli (`tests/fake_gwscli.py`) that keeps sign-in state in the same
config folder the real binary would use, so per-account isolation is tested for real.
Run them with the Python from a hermes-agent checkout's venv; with hermes-agent cloned next
to this repo:

```powershell
..\hermes-agent\.venv\Scripts\python.exe -m pytest -q
```

CI (`.github/workflows/ci.yml`) runs the same tests on Ubuntu, macOS and Windows against a fresh
hermes-agent checkout.

## License

MIT
