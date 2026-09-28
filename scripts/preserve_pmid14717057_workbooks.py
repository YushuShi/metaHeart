"""Publish Artifact Tool-authored values with all unrelated XLSX parts intact.

The narrow edit adds one scientific result row. Preserve native styles, filters,
panes and other sheets from the original package; only sheet1 data coordinates,
dimension and filter extents change, including the workbook's hidden filter
defined name. Openpyxl is used solely to read and verify.
"""
from __future__ import annotations
import copy
import hashlib
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / 'evidence-revisions/2026-09-28-pmid14717057-p-values'
NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
ET.register_namespace('', NS)


def q(name):
    return '{' + NS + '}' + name


def values(raw):
    book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False)
    try:
        return {sheet.title: [list(row) for row in sheet.iter_rows(values_only=True)] for sheet in book.worksheets}
    finally:
        book.close()


def preserve(original, authored, item):
    old_values, new_values = values(original), values(authored)
    first = next(iter(old_values))
    expected = [item['headers'], *item['rows']]
    if new_values[first] != expected:
        raise ValueError('Artifact Tool export differs from the calculation payload.')
    old_by_exposure = {row[0]: row for row in old_values[first][1:]}
    new_by_exposure = {row[0]: row for row in expected[1:]}
    if set(new_by_exposure) - set(old_by_exposure) != {'dihomo_gamma_linolenic_acid'}:
        raise ValueError('Expected exactly one new DGLA row.')
    if any(new_by_exposure[name] != row for name, row in old_by_exposure.items()):
        raise ValueError('An unrelated scientific result changed.')
    with zipfile.ZipFile(io.BytesIO(original)) as old, zipfile.ZipFile(io.BytesIO(authored)) as new:
        text = old.read('xl/worksheets/sheet1.xml').decode()
        root = ET.fromstring(text)
        data = root.find(q('sheetData'))
        old_rows = list(data)
        templates = {name: old_rows[index] for index, name in enumerate(old_by_exposure, 1)}
        authored_root = ET.fromstring(new.read('xl/worksheets/sheet1.xml'))
        authored_rows = list(authored_root.find(q('sheetData')))
        shared = []
        if 'xl/sharedStrings.xml' in new.namelist():
            shared = [''.join(item.itertext()) for item in ET.fromstring(new.read('xl/sharedStrings.xml'))]
        result = ET.Element(q('sheetData'))
        result.append(copy.deepcopy(old_rows[0]))
        for index, row_values in enumerate(expected[1:], 2):
            name = row_values[0]
            if name in templates:
                row = copy.deepcopy(templates[name])
                row.set('r', str(index))
                for cell in row:
                    cell.set('r', re.sub(r'\d+$', str(index), cell.get('r')))
            else:
                row = copy.deepcopy(authored_rows[index - 1])
                template_cells = {re.sub(r'\d+', '', cell.get('r')): cell for cell in old_rows[-1]}
                for cell in row:
                    column = re.sub(r'\d+', '', cell.get('r'))
                    template = template_cells.get(column)
                    if template is not None and template.get('s') is not None:
                        cell.set('s', template.get('s'))
                    else:
                        cell.attrib.pop('s', None)
                    if cell.get('t') == 's':
                        value = shared[int(cell.find(q('v')).text)]
                        for child in list(cell):
                            cell.remove(child)
                        cell.set('t', 'inlineStr')
                        ET.SubElement(ET.SubElement(cell, q('is')), q('t')).text = value
            result.append(row)
        replacement = ET.tostring(result, encoding='unicode')
        text = re.sub(r'<sheetData>.*?</sheetData>', lambda _: replacement, text, count=1, flags=re.S)
        extent = 'A1:K' + str(len(expected))
        text = re.sub(r'(<dimension\b[^>]*\bref=")[^"]+("[^>]*/>)', lambda m: m[1] + extent + m[2], text, count=1)
        text = re.sub(r'(<autoFilter\b[^>]*\bref=")[^"]+("[^>]*>)', lambda m: m[1] + extent + m[2], text, count=1)
        workbook = old.read('xl/workbook.xml').decode()
        filter_range = "'" + first.replace("'", "''") + "'!$A$1:$K$" + str(len(expected))
        pattern = r'(<definedName\b(?=[^>]*\bname="_xlnm\._FilterDatabase")(?=[^>]*\blocalSheetId="0")[^>]*>)[^<]+(</definedName>)'
        workbook, replacements = re.subn(pattern, lambda m: m[1] + filter_range + m[2], workbook)
        if replacements != 1:
            raise ValueError('Expected exactly one original filter defined name for the edited sheet.')
        changed_parts = {'xl/worksheets/sheet1.xml': text.encode(), 'xl/workbook.xml': workbook.encode()}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as out:
            for info in old.infolist():
                out.writestr(copy.copy(info), changed_parts.get(info.filename, old.read(info.filename)))
        final = buffer.getvalue()
        with zipfile.ZipFile(io.BytesIO(final)) as out:
            unchanged_parts = [name for name in old.namelist() if name not in changed_parts]
            assert all(old.read(name) == out.read(name) for name in unchanged_parts)
            assert ET.fromstring(out.read('xl/worksheets/sheet1.xml')).find(q('autoFilter')).get('ref') == extent
            names = ET.fromstring(out.read('xl/workbook.xml')).find(q('definedNames'))
            assert next(name.text for name in names if name.get('name') == '_xlnm._FilterDatabase' and name.get('localSheetId') == '0') == filter_range
    final_values = values(final)
    assert final_values[first] == expected
    assert {k: v for k, v in final_values.items() if k != first} == {k: v for k, v in old_values.items() if k != first}
    return final, {'unchanged_package_parts': len(unchanged_parts), 'changed_package_parts': sorted(changed_parts),
                   'filter_defined_name': filter_range, 'unrelated_result_rows_unchanged': len(old_by_exposure),
                   'all_final_cells_verified': len(expected) * len(item['headers']), 'other_sheets_unchanged': len(old_values) - 1}


if __name__ == '__main__':
    staging = Path(sys.argv[1])
    receipts, staged = [], []
    for item in json.loads((AUDIT / 'workbook_payload.json').read_text())['workbooks']:
        original = (staging / f"original_{item['mode']}.xlsx").read_bytes()
        if hashlib.sha256(original).hexdigest() != item['before_sha256']:
            raise ValueError('Original workbook snapshot differs.')
        final, receipt = preserve(original, (staging / f"authored_{item['mode']}.xlsx").read_bytes(), item)
        receipt.update(path=item['path'], before_sha256=item['before_sha256'], after_sha256=hashlib.sha256(final).hexdigest())
        staged.append((ROOT / item['path'], final))
        receipts.append(receipt)
    for path, final in staged:
        temporary = path.with_suffix('.xlsx.tmp')
        temporary.write_bytes(final)
        temporary.replace(path)
    (AUDIT / 'workbook_preservation.json').write_text(json.dumps(receipts, indent=2) + '\n')
    print(json.dumps(receipts, indent=2))
