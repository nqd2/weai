---
name: gdrive
description: Browse, search, download, export, upload, comment on, and organize Google Drive files and folders via gdrive_readonly and gdrive_mutate.
---

# Google Drive (`gdrive_readonly` & `gdrive_mutate`)

Work with Google Drive files and folders using the **file ID** (after `/d/` or `/folders/` in a `https://drive.google.com/...` URL).

> **SAFETY RULES:**
> - **Reach for `gdrive_readonly` first.** Never run `empty-trash`, `trash`, or `share` unless explicitly asked by the user.
> - All local file paths in arguments must stay inside `inputs/`, `work/`, or `outputs/`.
> - Moving a file out of a shared folder (`mv`) strips folder-inherited permissions — warn the user before doing so.

## Common Commands

**`gdrive_readonly`:**
- `ls`: `[]` or `[FOLDER_ID, '--max', '50']` (supports `--trashed`)
- `search`: `['--name-contains', 'report']`, `['--content-contains', 'budget']`, `['--parent-id', FOLDER_ID, '--type', 'spreadsheet']`
- `recent`: `['--max', '10']`
- `starred`: `[]`
- `info`: `[FILE_ID, '--json']`
- `capabilities`: `[FILE_ID, '--filter', 'canEdit,canComment']`
- `url`: `[FILE_ID]`
- `tree`: `[FOLDER_ID]`
- `count`: `[FOLDER_ID]`
- `permissions`: `[FILE_ID, '--json']`
- `audit-permissions`: `[FOLDER_ID]`
- `revisions`: `[FILE_ID]`
- `list-comments`: `[FILE_ID, '--json']`
- `quota`: `[]`
- `download`: `[FILE_ID, '--out', 'work/file.pdf']`
- `export`: `[FILE_ID, 'work/sheet.xlsx', '--format', 'xlsx']`
  - Docs formats: `pdf`, `docx`, `txt`, `md`, `html`
  - Sheets formats: `pdf`, `xlsx`, `csv`, `tsv`
  - Slides formats: `pdf`, `pptx`, `txt`

**`gdrive_mutate` (always requires user approval):**
- `upload`: `['outputs/report.pdf', '--parent', FOLDER_ID]`
- `update`: `[FILE_ID, 'work/updated.txt']`
- `mkdir`: `['New Folder', '--parent', FOLDER_ID]`
- `cp`: `[FILE_ID, 'Copy Name', '--parent', FOLDER_ID]`
- `mv`: `[FILE_ID, NEW_PARENT_ID]`
- `rename`: `[FILE_ID, 'New Name']`
- `create-shortcut`: `[FILE_ID, FOLDER_ID]`
- `add-comment`: `[FILE_ID, 'Comment text']`
- `reply-comment`: `[FILE_ID, COMMENT_ID, 'Reply text']`
- `resolve-comment`: `[FILE_ID, COMMENT_ID, 'Resolved']`
- `share`: `[FILE_ID, '--email', 'user@example.com', '--role', 'writer']` (avoid `--type anyone` unless explicitly requested)
- `remove-permission`, `trash`, `untrash`, `empty-trash`.
