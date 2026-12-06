---
name: workspace
description: Use several Google Workspace accounts (Gmail, Calendar, Drive, Docs, Sheets, Slides, Chat, People, Tasks) through Google's official gwscli, with the gwscli_* tools.
---

# Google Workspace across several accounts (gwscli)

The user can have several Google accounts here (for example `system`, `work`, `personal`).
Each one has its own sign-in. You reach them through four tools:

| Tool | Use it for |
|---|---|
| `gwscli_accounts` | Which accounts exist, their emails, the default, and what each may read or write. |
| `gwscli_help` | The flags of an action (`service` + `action`) or its output shape (`schema: true`). |
| `gwscli_run` | One action on one account. Reads run at once; changes ask the user first. |
| `gwscli_fanout` | The same **read** action on several accounts at once, one result per account. |

## How to work

1. **Start with `gwscli_accounts`** when the request involves Google data, unless you already
   know the accounts from earlier in this conversation.
2. **Pick the account.** Use the one the user names (by name or email). With no name, a read
   may use the default account or `gwscli_fanout` across all of them; a change must never
   guess: if more than one account could be meant, ask which one.
3. **Check flags before an unfamiliar action** with `gwscli_help {"service": ..., "action": ...}`.
   Pass flags in `args` without dashes: `{"query": "is:unread", "pageSize": 20}`. Lists repeat a
   flag: `{"to": ["a@example.com", "b@example.com"]}`.
4. **Questions across accounts** ("anything urgent in my inboxes?", "what's on today?") use
   `gwscli_fanout` with a read action, then merge the answers and say which account each
   item came from.
5. **Changes** (send, reply, forward, create, update, share, trash, delete, label, complete)
   go through `gwscli_run`. Hermes shows the user a one-line summary and waits for a yes. If
   the user says no, or the result says approval was not given, stop and ask how to proceed;
   never try another route.
6. **`needs_confirmation`**: Google protects mail from outside senders, so even a read can
   need the user's OK. Repeat the *same* call with `"confirm_external": true` (for
   `gwscli_fanout`, limit `accounts` to the ones that asked). Hermes then shows the user
   gwscli's own question. If they decline, say so and stop; don't work around it with an
   IDs-only view or another query. Never set `confirm_external` on a first try.
   In a scheduled job, retry the same way: the read goes through if the user chose
   **Always** for it earlier. If it is blocked, report which account and `service.action`
   needs an Always (the user approves it once in a chat) and stop.
7. **Not signed in or missing access**: the result says so and names the command. Pass that on:
   the user runs `hermes gwscli login <account> <service>` in a terminal (adding
   `--client-file <their OAuth client JSON>` for a new account). You cannot sign in for them.

## Common actions

| Goal | service / action | Useful args |
|---|---|---|
| Find mail | `gmail` / `search_threads` | `query`, `pageSize` (max 50), `view` |
| Read a thread | `gmail` / `get_thread` | `threadId` |
| Draft (safer than sending) | `gmail` / `create_draft` | `to`, `subject`, `body` |
| Send / reply / forward | `gmail` / `send_message`, `reply`, `forward` | `to`, `subject`, `body`, `messageId`, `replyAll` |
| Agenda | `calendar` / `list_events` | see `gwscli_help` for the time-range flags |
| Free time | `calendar` / `suggest_time` | see `gwscli_help` |
| New event | `calendar` / `create_event` | `summary`, `startTime`, `endTime`, `attendeeEmails`, `timeZone` |
| Find files | `drive` / `search_files` | `query` |
| Read a file or Doc | `drive` / `read_file_content`, `docs` / `read_doc` | `fileId` / `documentId` |
| Sheet values | `sheets` / `get_values` | `spreadsheetId`, `range` |
| Tasks | `tasks` / `list_task_lists`, `list_tasks`, `create_task` | see `gwscli_help` |

## Gmail query tips

- Senders and recipients: `from:`, `to:`, `cc:`. Dates: `newer_than:2d`, `older_than:1y`,
  `after:2026/02/01 before:2026/02/02` (`before:` excludes that day).
- Status: `is:unread`, `is:starred`, `is:important`. Places: `in:inbox`, `in:sent`,
  `category:primary`. Content: `has:attachment`, `subject:(budget review)`.
- Combine with spaces (AND), `OR`, `-` to exclude and `( )` to group. Quote IDs with dashes:
  `"INV-12345"`.
- Prefer a few distinctive keywords over a long copied subject line.

## Limits

- Uploads (`drive create_file` with `filePath`) and attachments given as file paths must be in
  the plugin's upload folder; `hermes gwscli where` shows it. Text content can be passed directly.
- Large results are cut, with a note saying so. Ask for less: a smaller `pageSize`, a stricter
  `query`, or a specific id.
- Some reads return plain text (document content) rather than JSON.
