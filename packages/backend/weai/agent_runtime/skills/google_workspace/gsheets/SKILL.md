---
name: gsheets
description: Read, write, format, validate, and manage Google Sheets via gsheets_readonly and gsheets_mutate.
---

# Google Sheets (`gsheets_readonly` & `gsheets_mutate`)

Work with Google Sheets using the **spreadsheet ID** (the segment between `/d/` and `/edit` in `https://docs.google.com/spreadsheets/d/<SPREADSHEET_ID>/edit`).

> **CRITICAL RULES:**
> - **Never** scrape `docs.google.com/spreadsheets/...` URLs with web tools — always use `gsheets_readonly` / `gdrive_readonly`.
> - **Never** run destructive commands (`delete`, `delete-sheet`, `delete-rows`, `delete-cols`, `clear`) or broad `share` without explicit user instruction.
> - **Write the narrowest range that does the job.** Never overwrite formula cells or total rows to edit a few inputs.

---

## Antigravity 4-Step Workflow for Template / Complex Spreadsheets

Whenever filling, auditing, or modifying a structured Google Sheet (especially templates with formulas, dropdowns, merged cells, or cell notes):

1. **Deep Read & Structure Audit**:
   - List tabs: `gsheets_readonly(command='list-sheets', args=[SPREADSHEET_ID, '--json'])`
   - Export `.xlsx` to `work/sheet.xlsx`:
     `gdrive_readonly(command='export', args=[SPREADSHEET_ID, 'work/sheet.xlsx', '--format', 'xlsx'])`
   - Inspect all notes/comments, merged cells, data validations (dropdowns), and shared formulas in one command:
     `run_workspace_command(command='python /app/packages/backend/weai/agent_runtime/skills/google_workspace/gsheets/scripts/inspect_xlsx.py work/sheet.xlsx --sheets "Tab1,Tab2"')`
     *(Run without `--sheets` first if you only want the sheet list and top rows, then filter `--sheets` for large workbooks.)*

2. **Live Formula & Cell Diagnostics**:
   - Check live formulas before writing:
     `gsheets_readonly(command='read', args=[SPREADSHEET_ID, "'Tab1'!A1:E20", '--value-render-option', 'FORMULA', '--json'])`
   - Inspect cell formatting, wrap, and validation rules:
     `gsheets_readonly(command='inspect-cell', args=[SPREADSHEET_ID, "'Tab1'!B4", '--json'])`

3. **Narrow-Range Atomic Batch Write**:
   - Stage JSON operations in `work/batch.json` using `write_workspace_file` (never overwrite formula columns/total rows):
     ```json
     [
       {"op": "write", "range": "'Tab1'!B4:C7", "data": [["Alice", 6], ["Bob", 5]]},
       {"op": "write", "range": "'Tab1'!H4:N10", "data": [["-", "Task 1", "2026-12-10", "Alice", "Details", 2.5, "未着手"]]}
     ]
     ```
   - **Important**: The field name is **`data`** (2D array `[[...]]`), **NOT** `values` (unknown fields fail strictly). Allowed ops: `read`, `write`, `append`, `clear`.
   - Execute `gsheets_mutate(command='batch', args=[SPREADSHEET_ID, '-f', 'work/batch.json'], summary='Write Table 1 inputs and Table 2 tasks to Tab1 (preserving formulas)')`.

4. **Mandatory Post-Write Verification**:
   - Re-read computed cells to confirm formulas evaluate cleanly (zero `#REF!`, `#DIV/0!`, `#VALUE!`, `#NAME?`, `#N/A` errors):
     `gsheets_readonly(command='read', args=[SPREADSHEET_ID, "'Tab1'!B3:E12", '--json'])`
   - Verify data validations/wrapping on modified ranges:
     `gsheets_readonly(command='inspect-cell', args=[SPREADSHEET_ID, "'Tab1'!K4", '--json'])`

---

## Common Commands Reference

**`gsheets_readonly`:**
- `list`: `[query]` — search spreadsheets in Drive
- `info`: `[SPREADSHEET_ID, '--json']`
- `list-sheets`: `[SPREADSHEET_ID, '--json']`
- `read`: `[SPREADSHEET_ID, "'Sheet1'!A1:D20", '--json']` (add `'--value-render-option', 'FORMULA'` for formulas)
- `read-all`: `[SPREADSHEET_ID, '--json']` (add `'--markdown-links'` to preserve links & Smart Chips)
- `read-links`: `[SPREADSHEET_ID, "'Sheet1'!A1:D20", '--json']`
- `inspect-cell`: `[SPREADSHEET_ID, "'Sheet1'!B4", '--json']`
- `list-comments`: `[SPREADSHEET_ID, '--json']`
- `list-named-ranges`, `list-filter-views`, `list-revisions`, `get-settings`
- `export`: `[SPREADSHEET_ID, 'outputs/export.csv', '--format', 'csv', '--sheet', 'TabName']` (supports `csv`, `xlsx`, `pdf`, `ods`, `tsv`, `png`)
- `export-chart`: `[SPREADSHEET_ID, '--chart-id', '1', '--output', 'outputs/chart.png']`

**`gsheets_mutate` (always requires user approval):**
- `write`: `[SPREADSHEET_ID, "'Sheet1'!A1:B2", 'Name,Age|Alice,30']`
- `append`: `[SPREADSHEET_ID, "'Sheet1'!A1", 'Bob,25']`
- `batch`: `[SPREADSHEET_ID, '-f', 'work/batch.json']`
- `raw-batch`: `[SPREADSHEET_ID, '-f', 'work/raw_requests.json']`
- `create`: `['--title', 'New Spreadsheet']`
- `copy-spreadsheet`: `[SPREADSHEET_ID, 'Copy Title']`
- `add-sheet`: `[SPREADSHEET_ID, '--title', 'Sheet2']`
- `rename-sheet`: `[SPREADSHEET_ID, '--sheet-id', '0', '--title', 'Main']`
- `copy-sheet`: `[SPREADSHEET_ID, '--sheet-id', '0', '--dest', OTHER_SPREADSHEET_ID]`
- `format`: `[SPREADSHEET_ID, '--sheet-id', '0', '--start-row', '0', '--end-row', '1', '--start-col', '0', '--end-col', '5', '--bold', '--wrap']`
- `data-validation`: `[SPREADSHEET_ID, "'Sheet1'!B1:B10", '--values', 'Yes,No,Maybe']`
- `formula-fill`: `[SPREADSHEET_ID, '--range', "'Sheet1'!C1:C10", '--formula', '=B1+A1']`
- `notes`, `import-csv`, `add-comment`, `reply-comment`, `resolve-comment`, `sort`, `freeze`, `borders`, `merge`, `unmerge`, `autosize`, `set-col-width`, `conditional-format`, `add-chart`, `pivot`, `insert-rows`, `insert-cols`.
