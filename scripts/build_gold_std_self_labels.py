"""Build a bounded, engine-independent research corpus from local XLSX cases.

This deliberately does not invent DRG/DIP groups.  Every record is marked as a
self-labelled research observation and remains ineligible for the independent
golden-case denominator.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
RID = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
CODE_SPLIT = re.compile(r'[,，]')


def col_number(ref):
    letters = re.match(r'([A-Z]+)', ref).group(1)
    value = 0
    for char in letters:
        value = value * 26 + ord(char) - 64
    return value


def read_xlsx(path):
    raw = path.read_bytes()
    with ZipFile(path) as archive:
        strings = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            root = ET.fromstring(archive.read('xl/sharedStrings.xml'))
            strings = [''.join(t.text or '' for t in item.iter('{%s}t' % NS['m']))
                       for item in root.findall('m:si', NS)]
        workbook = ET.fromstring(archive.read('xl/workbook.xml'))
        relations = ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
        targets = {item.attrib['Id']: item.attrib['Target'] for item in relations}
        sheets = []
        for sheet in workbook.find('m:sheets', NS):
            target = targets[sheet.attrib[RID]]
            target = target.lstrip('/') if target.startswith('/') else 'xl/' + target
            xml = ET.fromstring(archive.read(target))
            rows = []
            for row in xml.findall('.//m:sheetData/m:row', NS):
                values = {}
                for cell in row.findall('m:c', NS):
                    value = cell.find('m:v', NS)
                    if value is None:
                        continue
                    text = value.text or ''
                    if cell.attrib.get('t') == 's':
                        text = strings[int(text)]
                    values[col_number(cell.attrib['r'])] = text
                if values:
                    rows.append((int(row.attrib['r']), values))
            sheets.append((sheet.attrib['name'], rows))
    return raw, sheets


def split_codes(value):
    if not value:
        return []
    return [item.strip() for item in CODE_SPLIT.split(str(value)) if item.strip()]


def build_case(headers, values):
    def get(*names):
        for name in names:
            if name in headers:
                value = values.get(headers[name], '')
                if value != '':
                    return value
        return None

    diagnoses = split_codes(get('主要诊断编码', '诊断编码'))
    procedures = split_codes(get('手术操作编码'))
    if not procedures:
        for name, column in headers.items():
            if name.startswith('手术及操作编码'):
                procedures.extend(split_codes(values.get(column, '')))
    case = {}
    if diagnoses:
        case['principal_diagnosis'] = diagnoses[0]
        if len(diagnoses) > 1:
            case['secondary_diagnoses'] = diagnoses[1:]
    if procedures:
        case['principal_procedure'] = procedures[0]
        if len(procedures) > 1:
            case['secondary_procedures'] = procedures[1:]
    for output, names in {
            'age': ('年龄',), 'age_days': ('新生儿年龄天',),
            'birth_weight': ('新生儿出生体重',), 'sex': ('性别',),
            'length_of_stay': ('住院天数',)}.items():
        value = get(*names)
        if value is not None:
            case[output] = value
    return case


def build(paths):
    records = []
    sources = []
    for path in sorted(paths):
        raw, sheets = read_xlsx(path)
        source = {'file': path.name, 'sha256': hashlib.sha256(raw).hexdigest(), 'sheets': []}
        sources.append(source)
        for sheet_name, rows in sheets:
            if not rows:
                continue
            header_row, header_values = rows[0]
            headers = {value: column for column, value in header_values.items() if value}
            source['sheets'].append({'name': sheet_name, 'header_row': header_row,
                                     'rows': max(0, len(rows) - 1)})
            for row_number, values in rows[1:]:
                case = build_case(headers, values)
                records.append({
                    'id': f'{path.stem}:{sheet_name}:{row_number}',
                    'source': {'file': path.name, 'sha256': source['sha256'],
                               'sheet': sheet_name, 'row': row_number},
                    'review_status': 'synthetic',
                    'provenance': 'synthetic',
                    'self_label': {
                        'status': 'not_assessed', 'group': None,
                        'reason_codes': ['SELF_LABEL_NO_EXTERNAL_EXPECTATION'],
                        'independent': False,
                    },
                    'case': case,
                })
    return {'format_version': '1.0-self-labeled', 'production_ready': False,
            'independent_golden_cases': 0, 'sources': sources,
            'records': records, 'record_count': len(records)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('inputs', nargs='+', type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = build(args.inputs)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'output': str(args.output), 'records': report['record_count'],
                      'independent_golden_cases': 0}, ensure_ascii=False))


if __name__ == '__main__':
    main()
