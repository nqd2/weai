#!/usr/bin/env python3
"""Inspect an exported .xlsx workbook's structure, notes, merges, validations, and formulas."""

from __future__ import annotations

import argparse
import json
import os
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

_MAIN_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_NS = {'m': _MAIN_NS, 'r': _REL_NS}


def _read_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    if 'xl/sharedStrings.xml' not in archive.namelist():
        return []
    root = ET.fromstring(archive.read('xl/sharedStrings.xml'))
    strings: list[str] = []
    for si in root.findall('m:si', _NS):
        strings.append(''.join(t.text or '' for t in si.findall('.//m:t', _NS)))
    return strings


def _workbook_sheets(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    wb = ET.fromstring(archive.read('xl/workbook.xml'))
    rels = ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
    rel_map = {r.attrib['Id']: r.attrib['Target'] for r in rels}
    sheets: list[tuple[str, str]] = []
    for sh in wb.findall('.//m:sheet', _NS):
        name = sh.attrib['name']
        rid = sh.attrib.get(f'{{{_REL_NS}}}id', '')
        target = rel_map.get(rid, '')
        if target and not target.startswith('xl/'):
            target = 'xl/' + target.lstrip('/')
        if target in archive.namelist():
            sheets.append((name, target))
    return sheets


def _parse_comments(archive: zipfile.ZipFile, sheet_path: str) -> dict[str, str]:
    base = os.path.basename(sheet_path)
    rels_path = f'xl/worksheets/_rels/{base}.rels'
    comments: dict[str, str] = {}
    if rels_path not in archive.namelist():
        return comments
    rels_root = ET.fromstring(archive.read(rels_path))
    for rel in rels_root:
        if 'comments' not in rel.attrib.get('Type', ''):
            continue
        target = rel.attrib.get('Target', '').replace('../', 'xl/')
        if target not in archive.namelist():
            continue
        croot = ET.fromstring(archive.read(target))
        for comment in croot.findall('.//m:comment', _NS):
            ref = comment.attrib.get('ref', '')
            txt = ''.join(t.text or '' for t in comment.findall('.//m:t', _NS))
            if ref:
                comments[ref] = txt
    return comments


def _parse_validations(sroot: ET.Element) -> list[dict[str, Any]]:
    validations: list[dict[str, Any]] = []
    for dv in sroot.findall('.//m:dataValidation', _NS):
        f1 = dv.find('m:formula1', _NS)
        f2 = dv.find('m:formula2', _NS)
        validations.append(
            {
                'sqref': dv.attrib.get('sqref', ''),
                'type': dv.attrib.get('type', ''),
                'formula1': f1.text if f1 is not None else None,
                'formula2': f2.text if f2 is not None else None,
            }
        )
    return validations


def _cell_value(cell: ET.Element, shared_strings: list[str]) -> str | None:
    cell_type = cell.attrib.get('t')
    val_el = cell.find('m:v', _NS)
    inline_el = cell.find('m:is', _NS)
    if cell_type == 's' and val_el is not None and val_el.text is not None:
        idx = int(val_el.text)
        return shared_strings[idx] if 0 <= idx < len(shared_strings) else val_el.text
    if cell_type == 'inlineStr' and inline_el is not None:
        return ''.join(x.text or '' for x in inline_el.findall('.//m:t', _NS))
    if val_el is not None:
        return val_el.text
    return None


def _parse_sheet_rows(
    sroot: ET.Element,
    shared_strings: list[str],
    max_rows: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    formulas: list[dict[str, Any]] = []
    shared_masters: dict[str, str] = {}

    for row in sroot.findall('.//m:sheetData/m:row', _NS):
        cells: dict[str, Any] = {}
        for cell in row.findall('m:c', _NS):
            ref = cell.attrib.get('r', '')
            val = _cell_value(cell, shared_strings)
            formula_el = cell.find('m:f', _NS)
            formula_str: str | None = None
            if formula_el is not None:
                si = formula_el.attrib.get('si')
                if formula_el.text:
                    formula_str = formula_el.text
                    if si and formula_el.attrib.get('t') == 'shared':
                        shared_masters[si] = f'{formula_el.text} (shared:{formula_el.attrib.get("ref", ref)})'
                elif si and si in shared_masters:
                    formula_str = f'shared_ref:{si} <- {shared_masters[si]}'
                formulas.append({'cell': ref, 'formula': formula_str, 'value': val})
            if val is not None or formula_str is not None:
                cells[ref] = {'value': val, 'formula': formula_str} if formula_str else val
        if cells and len(rows) < max_rows:
            rows.append({'row': int(row.attrib.get('r', '0')), 'cells': cells})
    return rows, formulas


def inspect_workbook(
    xlsx_path: Path,
    *,
    sheet_names: set[str] | None = None,
    max_rows: int = 200,
) -> dict[str, Any]:
    """Return structured sheet catalog, comments, merges, validations, formulas, and rows."""
    with zipfile.ZipFile(xlsx_path) as archive:
        shared_strings = _read_shared_strings(archive)
        catalog = _workbook_sheets(archive)
        sheets_data: list[dict[str, Any]] = []
        for name, target in catalog:
            if sheet_names is not None and name not in sheet_names:
                continue
            sroot = ET.fromstring(archive.read(target))
            merges = [mc.attrib.get('ref', '') for mc in sroot.findall('.//m:mergeCell', _NS) if mc.attrib.get('ref')]
            rows, formulas = _parse_sheet_rows(sroot, shared_strings, max_rows=max_rows)
            sheets_data.append(
                {
                    'name': name,
                    'path': target,
                    'comments': _parse_comments(archive, target),
                    'merged_cells': merges,
                    'data_validations': _parse_validations(sroot),
                    'formulas': formulas,
                    'rows': rows,
                }
            )
    return {
        'file': str(xlsx_path),
        'all_sheets': [name for name, _ in catalog],
        'inspected_sheets': sheets_data,
    }


def _format_sheet_report(sheet: dict[str, Any]) -> list[str]:
    lines = [f'\n################ SHEET: {sheet["name"]} ({sheet["path"]}) ################']
    if sheet['comments']:
        lines.append('=== CELL NOTES / COMMENTS ===')
        lines.extend(f'  [{ref}]: {txt!r}' for ref, txt in sheet['comments'].items())
    if sheet['merged_cells']:
        lines.append('=== MERGED CELLS ===')
        lines.append('  ' + ', '.join(sheet['merged_cells']))
    if sheet['data_validations']:
        lines.append('=== DATA VALIDATIONS ===')
        lines.extend(
            f'  sqref={dv["sqref"]} type={dv["type"]} formula1={dv["formula1"]!r}'
            for dv in sheet['data_validations']
        )
    if sheet['formulas']:
        lines.append('=== FORMULAS ===')
        lines.extend(
            f'  {item["cell"]}: ={item["formula"]} (val={item["value"]!r})'
            for item in sheet['formulas']
        )
    lines.append('=== CELLS ===')
    for row in sheet['rows']:
        parts = [
            (
                f'{ref}=({entry["value"]!r}) [FORMULA: {entry["formula"]}]'
                if isinstance(entry, dict)
                else f'{ref}={entry!r}'
            )
            for ref, entry in row['cells'].items()
        ]
        lines.append(f'Row {row["row"]}: ' + ' | '.join(parts))
    return lines


def _format_text_report(report: dict[str, Any]) -> str:
    lines = [f'FILE: {report["file"]}', f'ALL_SHEETS: {report["all_sheets"]}']
    for sheet in report['inspected_sheets']:
        lines.extend(_format_sheet_report(sheet))
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Inspect OOXML structure of an exported .xlsx workbook.')
    parser.add_argument('xlsx_path', type=Path, help='Path to exported .xlsx file (e.g. work/sheet.xlsx)')
    parser.add_argument('--sheets', default=None, help='Comma-separated sheet names to inspect')
    parser.add_argument('--json', action='store_true', dest='json_output', help='Emit structured JSON')
    parser.add_argument('--max-rows', type=int, default=200, help='Maximum populated rows per sheet (default: 200)')
    parser.add_argument('--max-chars', type=int, default=16000, help='Maximum output characters (default: 16000)')
    args = parser.parse_args(argv)

    if not args.xlsx_path.is_file():
        print(f'File not found: {args.xlsx_path}', file=sys.stderr)
        return 2

    sheet_filter = {s.strip() for s in args.sheets.split(',') if s.strip()} if args.sheets else None
    report = inspect_workbook(args.xlsx_path, sheet_names=sheet_filter, max_rows=max(1, args.max_rows))
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.json_output else _format_text_report(report)
    if len(text) > args.max_chars:
        text = text[: args.max_chars] + '\n... output truncated; pass --sheets "TabName" to narrow scope ...'
    print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
