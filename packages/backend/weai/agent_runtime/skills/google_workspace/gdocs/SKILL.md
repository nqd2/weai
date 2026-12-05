---
name: gdocs
description: Read, create, edit, format, and export Google Docs via gdocs_readonly and gdocs_mutate.
---

# Google Docs (`gdocs_readonly` & `gdocs_mutate`)

Work with Google Docs using the **document ID** (the segment between `/d/` and `/edit` in `https://docs.google.com/document/d/<DOCUMENT_ID>/edit`).

> **SAFETY & ENCODING RULES:**
> - **Never** run `delete-doc`, `delete`, `clear`, `delete-tab`, `delete-comment`, or broad `share` without explicit user instruction.
> - Google Docs indices use **UTF-16 code units**, not byte/character counts. Prefer content-aware commands (`sed`, `format-text --text "..."`, `batch`) over manual `--start`/`--end` index arithmetic.

## Common Commands

**`gdocs_readonly`:**
- `read`: `[DOC_ID]` (supports `'--tab', TAB_ID`, `'--comments'`)
- `info`: `[DOC_ID, '--json']`
- `structure`: `[DOC_ID]`
- `dump-body`: `[DOC_ID, '--json']`
- `list-tabs`: `[DOC_ID, '--json']`
- `read-tab`: `[DOC_ID, TAB_ID]`
- `list-comments`, `list-revisions`, `diff-revisions`, `pull-revision`, `word-count`, `toc`, `footnotes`, `style`, `list-images`, `extract-tables`, `extract-links`, `get-url`, `permissions`
- `pull`: `[DOC_ID, 'work/doc.md']` (or `export` to `pdf`/`docx`/`md`/`txt`)

**`gdocs_mutate` (always requires user approval):**
- `create`: `['--title', 'Document Title']`
- `append`: `[DOC_ID, 'New paragraph text']`
- `sed`: `[DOC_ID, '-f', 'work/updates.sed']` (batches table cell edits `s/|T.R.C|old/new/`, replacements `s/old/new/`, and `--bold` styles automatically)
- `batch`: `[DOC_ID, '-f', 'work/ops.json']`
- `format-text`: `[DOC_ID, '--bold', '--text', 'Target Text']`
- `import-md`: `['work/draft.md', '--title', 'Imported Doc']`
- `sync`: `[DOC_ID, 'work/draft.md']`
- `create-tab`, `rename-tab`, `duplicate-tab`, `move-tab`, `insert-table`, `update-table`, `style-table`, `add-comment`, `reply-comment`, `resolve-comment`.
