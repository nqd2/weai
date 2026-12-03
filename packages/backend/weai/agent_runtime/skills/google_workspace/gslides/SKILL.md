---
name: gslides
description: Read, create, update, and export Google Slides presentations via gslides_readonly and gslides_mutate.
---

# Google Slides (`gslides_readonly` & `gslides_mutate`)

Work with Google Slides using the **presentation ID** (between `/d/` and `/edit` in `https://docs.google.com/presentation/d/<PRESENTATION_ID>/edit`).

> **SAFETY RULES:**
> - **Never** run `delete-slide`, `delete-element`, or broad `share` without explicit user instruction.
> - Edit only the requested slides/elements; preserve existing themes, placeholders, and speaker notes.

## Common Commands

**`gslides_readonly`:**
- `read`: `[PRESENTATION_ID]` (or `'--json'`)
- `read-all`: `[PRESENTATION_ID]`
- `info`: `[PRESENTATION_ID, '--json']`
- `list-slides`: `[PRESENTATION_ID, '--json']`
- `list-elements`: `[PRESENTATION_ID, SLIDE_ID, '--json']`
- `get-page`: `[PRESENTATION_ID, SLIDE_ID, '--json']`
- `get-notes`: `[PRESENTATION_ID, SLIDE_ID]`
- `extract-images`: `[PRESENTATION_ID]`
- `export`: `[PRESENTATION_ID, 'outputs/deck.pdf', '--format', 'pdf']`
- `export-thumbnail`: `[PRESENTATION_ID, 'outputs/slide.png']`

**`gslides_mutate` (always requires user approval):**
- `create`: `['--title', 'My Presentation']`
- `copy`: `[PRESENTATION_ID, 'Copy Title']`
- `add-slide`, `duplicate`, `reorder-slide`
- `add-textbox`, `add-text`, `update-text`, `move-element`, `resize-element`, `update-shape`
- `add-image`, `insert-image-from-file`, `add-table`, `set-table-cell`, `set-background`, `set-notes`
- `batch`: `[PRESENTATION_ID, 'work/requests.json']`
