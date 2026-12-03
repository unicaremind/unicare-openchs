"""Import a source-bound ICD-11 code catalog, without inferring hierarchy edges."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from workbook_io import BoundedWorkbook, bounded_text, read_snapshot
from dip_audit_output import write_text

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
SHEET = 'ICD-11 MMS 简明编码列表'
PINNED_SHA256 = 'a085793294b8c321c069d3767b24e85b70d4374c1892c22ed92a5c9e27e274a8'


def convert(path):
    snapshot = read_snapshot(path)
    digest = hashlib.sha256(snapshot).hexdigest()
    records, seen, coordinates = [], set(), set()
    with BoundedWorkbook(snapshot) as workbook:
        sheets = workbook.xml('xl/workbook.xml').find('m:sheets', NS)
        if len(sheets) != 1 or sheets[0].get('name') != SHEET:
            raise ValueError('unexpected ICD-11 workbook sheets')
        rid = sheets[0].get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
        relations = [r for r in workbook.xml('xl/_rels/workbook.xml.rels') if r.get('Id') == rid]
        if (len(relations) != 1 or relations[0].get('TargetMode', 'Internal') != 'Internal'
                or relations[0].get('Target') not in ('worksheets/sheet1.xml', '/xl/worksheets/sheet1.xml')):
            raise ValueError('unexpected ICD-11 sheet relationship')
        strings = [bounded_text(t.text or '' for t in si.findall('.//m:t', NS))
                   for si in workbook.xml('xl/sharedStrings.xml').findall('m:si', NS)]
        for row in workbook.xml('xl/worksheets/sheet1.xml').findall('m:sheetData/m:row', NS):
            number = int(row.attrib['r'])
            values = {}
            for cell in row.findall('m:c', NS):
                address = cell.attrib['r']
                if address in coordinates or not re.fullmatch(r'[ABC]' + str(number), address):
                    raise ValueError('duplicate or unexpected ICD-11 cell')
                coordinates.add(address)
                if cell.find('m:f', NS) is not None:
                    raise ValueError('ICD-11 catalog formulas are unsupported')
                value = cell.find('m:v', NS)
                value = value.text if value is not None else ''
                if cell.get('t') == 's' and value:
                    if not value.isascii() or not value.isdigit() or int(value) >= len(strings):
                        raise ValueError('invalid ICD-11 shared string index')
                    value = strings[int(value)]
                elif cell.get('t') == 'inlineStr':
                    value = bounded_text(t.text or '' for t in cell.findall('.//m:t', NS))
                values[address[0]] = value
            if number == 1:
                if values.get('A') != '章节或编码' or values.get('B') != '中文名称' or not values.get('C', '').startswith('是否为有效码'):
                    raise ValueError('unexpected ICD-11 headers')
                continue
            code = values.get('A', '')
            if code:
                if code in seen:
                    raise ValueError('duplicate ICD-11 code')
                seen.add(code)
                if not values.get('B') or values.get('C') not in ('是', '否'):
                    raise ValueError('invalid ICD-11 catalog entry')
            kind = ('note' if not code else 'chapter' if code.startswith('第') else
                    'level_marker' if re.match(r'^L[0-9]+-', code) else 'code')
            records.append({'code': code or None, 'name': values.get('B', ''),
                            'valid_code': values.get('C') == '是', 'raw': values,
                            'kind': kind, 'source_coordinates': f'{SHEET}!A{number}:C{number}'})
    return {'artifact_kind': 'icd11_code_catalog', 'production_ready': False,
            'source_sha256': digest, 'snapshot_id': 'sha256:' + digest,
            'official_source_owner_confirmed': digest == PINNED_SHA256,
            'official_release_version': None, 'hierarchy_verified': False,
            'code_system': 'ICD-11-MMS', 'records': records,
            'counts': {'rows': len(records), 'nonempty_codes': len(seen),
                       'valid_code_rows': sum(r['valid_code'] for r in records),
                       'code_rows': sum(r['kind'] == 'code' for r in records)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('xlsx')
    parser.add_argument('output')
    args = parser.parse_args()
    catalog = convert(Path(args.xlsx))
    write_text(args.output, json.dumps(catalog, ensure_ascii=False, sort_keys=True) + '\n', limit=32 * 1024 * 1024)
    print(json.dumps({k: v for k, v in catalog.items() if k != 'records'}, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
