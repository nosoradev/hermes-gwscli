# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [0.1.3] - 2026-12-06

### Changed

- **A new account signs in with your own OAuth client file.** `hermes gwscli login` no
  longer copies `client_credentials.json` out of your existing gwscli sign-in. Pass
  `--client-file` the first time an account signs in; gwscli loads it into that account's
  folder, and later logins of the account keep it. The plugin never opens credential files.
- **gwscli's usage reporting is off by default.** The `telemetry` setting now defaults to
  `off`. Set it to `inherit` to leave gwscli's own setting alone. A profile that already
  saved `inherit` keeps it.

### Added

- **README: "What this plugin does with your data"**, covering the gwscli program, where
  sign-ins are kept, what reaches your model provider, local files, approvals and telemetry.

## [0.1.2] - 2026-12-06

### Changed

- **Scheduled jobs can read protected mail after a one-time "Always".** A read of outside
  senders' content is now approved per account and action (for example
  `gwscli_read:work:gmail.search_threads`) instead of per exact call. Choose **Always**
  once in a chat and Hermes saves it to the profile's `command_allowlist`, which it checks
  before refusing approvals in cron. Writes are still approved one call at a time and stay
  refused in cron.

## [0.1.1] - 2026-12-06

### Fixed

- **Reads that Google protects no longer just fail.** gwscli asks before an agent reads mail
  from outside senders, even for a plain read like `search_threads`. That read now returns
  `needs_confirmation`. The agent repeats it with `confirm_external: true`, and Hermes shows
  you gwscli's question through its approval prompt. Only an approved call answers
  `ALLOW_ONCE`. The same works per account in `gwscli_fanout`.
- **The model no longer sees gwscli's question**, which quotes subjects from outside senders
  and an instruction aimed at agents. Only your approval prompt shows it.
- **The tools no longer stay hidden for the first minute after a machine boots.** The
  availability check treated "never checked" as time 0, and `time.monotonic()` is under 60
  seconds right after boot (this failed CI on Ubuntu).
- **Fake-gwscli logs no longer interleave** under a fan-out in the tests (one file per call).

## [0.1.0] - 2026-12-06

### Added

- **Multiple Google accounts through Google's official gwscli.** Each account has its own
  isolated gwscli config folder. Your existing sign-in is offered in place as `system`.
- **Tools:** `gwscli_accounts`, `gwscli_help`, `gwscli_run`, and `gwscli_fanout` for
  read-only queries across accounts.
- **Approval for every write.** A `pre_tool_call` hook sends any action that is not a known
  read to Hermes' approval prompt. Only an approved call answers gwscli's own prompt with
  `ALLOW_ONCE`, and the single-use marker refuses writes that skipped the hook.
- **`hermes gwscli` subcommands:** `login`, `list`, `status`, `default`, `logout`, `where`.
  The `/gwscli` slash command lists accounts.
- **Bundled skill** `gwscli-workspace:workspace`.
- **Safeguards:** flags must use the `--key=value` form and `--oauth_token` is refused;
  uploads and attachment paths must be inside the upload folder; credential-like variables
  are removed from the child environment; calls run under a timeout and their output is
  capped.
