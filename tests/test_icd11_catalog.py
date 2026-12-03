"""Catalog import preserves source facts and never creates inferred parent edges."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from import_icd11_xlsx import convert, SHEET


class ICD11CatalogTests(unittest.TestCase):
    def workbook(self, root, rows):
        path = root / 'source.xlsx'
        ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        rows = [('章节或编码', '中文名称', '是否为有效码'), *rows]
        xml = ''.join('<row r="%s">%s</row>' % (n, ''.join(
            '<c r="%s%s" t="inlineStr"><is><t>%s</t></is></c>' % (col, n, escape(v))
            for col, v in zip('ABC', row))) for n, row in enumerate(rows, 1))
        with ZipFile(path, 'w') as z:
            z.writestr('xl/workbook.xml', f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="{SHEET}" r:id="r1"/></sheets></workbook>')
            z.writestr('xl/_rels/workbook.xml.rels', '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr('xl/sharedStrings.xml', f'<sst xmlns="{ns}"/>')
            z.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{ns}"><sheetData>{xml}</sheetData></worksheet>')
        return path

    def test_names_flags_coordinates_and_no_inferred_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.workbook(Path(directory), [('L3-1A0', '标记', '否'), ('1A03', '类别', '否'), ('1A03.0', '示例名称', '是')])
            report = convert(path)
            self.assertEqual(report, convert(path))
            self.assertEqual(report['counts']['valid_code_rows'], 1)
            self.assertEqual(report['records'][0]['kind'], 'level_marker')
            self.assertEqual(report['records'][2]['name'], '示例名称')
            self.assertEqual(report['records'][2]['source_coordinates'], SHEET + '!A4:C4')
            self.assertFalse(report['official_source_owner_confirmed'])
            self.assertFalse(report['hierarchy_verified'])
            self.assertNotIn('parents', json.dumps(report))
            self.assertNotIn('closures', json.dumps(report))

    def test_duplicate_codes_and_invalid_flags_rejected(self):
        for rows in ([('A', '一', '是'), ('A', '二', '否')], [('A', '一', 'maybe')]):
            with self.subTest(rows=rows), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(ValueError):
                    convert(self.workbook(Path(directory), rows))

    def test_archive_limit_is_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.workbook(Path(directory), [('A', '一', '是')])
            with patch('workbook_io.MAX_ARCHIVE_BYTES', 1), self.assertRaises(ValueError):
                convert(path)
