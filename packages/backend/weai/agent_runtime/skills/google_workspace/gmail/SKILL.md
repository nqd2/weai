---
name: gmail
description: Search, read, draft, label, and send Gmail messages/threads via gmail_readonly and gmail_mutate.
---

# Gmail (`gmail_readonly` & `gmail_mutate`)

> **SAFETY RULES:**
> - Sending, replying, forwarding (`send`, `reply`, `forward`, `send-with-attachment`, `send-draft`) sends emails **as the user** — always confirm recipient, subject, and body in `summary`, and note that outbound sends are hard-blocked in unattended mode (use `create-draft` instead).
> - Never use `trash` or `delete-draft` without explicit user instruction.
> - Use `--max N` (NOT `--max_results`, `--limit`, `-n`, or `-l`). Place `--` before queries starting with `-`.

## Common Commands

**`gmail_readonly`:**
- `search`: `['is:unread from:alice@example.com', '--max', '5']`
- `read`: `['Dentist', '--max', '5']` (avoid `--json` on `read` unless needed — plain text avoids base64 bloat)
- `get`: `[MESSAGE_ID]`
- `threads`: `['subject:review', '--max', '5']`
- `get-thread`: `[THREAD_ID]`
- `drafts`: `['--json']`
- `get-draft`: `[DRAFT_ID]`
- `labels`, `get-label`, `list-reactions`, `get-vacation`, `history`
- `download-attachment`: `[MESSAGE_ID, ATTACHMENT_ID, 'outputs/attachment.bin']`

**`gmail_mutate` (always requires user approval):**
- `create-draft`: `['--to', 'user@example.com', '--subject', 'Subject', '--md', '--body-file', 'work/body.md']`
- `update-draft`: `[DRAFT_ID, '--body-file', 'work/body.md']`
- `send`, `send-with-attachment`, `reply`, `forward`, `send-draft`
- `create-label`, `update-label`, `add-label`, `remove-label`, `mark-read`, `mark-unread`, `archive`.
