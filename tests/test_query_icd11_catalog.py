"""Lookup keeps non-coding nodes distinct and enforces approved content identity."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from artifact_hash import canonical_json
from build_icd11_dictionary_source import APPROVAL_SCOPE
from query_icd11_catalog import query, read_catalog


class ICD11CatalogQueryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = {'code_system': 'ICD-11-MMS', 'source_sha256': 'a' * 64,
                        'records': [{'code': code, 'name': name, 'valid_code': valid,
                                     'kind': kind, 'source_coordinates': f'S!A{i}:C{i}'}
                                    for i, (code, name, valid, kind) in enumerate([
                                        ('第1章', '合成章节', False, 'chapter'),
                                        ('L1-A', '合成标记', False, 'level_marker'),
                                        ('A', '合成类目', False, 'code'),
                                        ('A.0', '合成有效码', True, 'code')], 2)]}
        self.options = {'code_system': 'ICD-11-MMS-CN', 'version': 'snapshot:' + 'a' * 64}
        approval = self.root / 'approval.json'
        approval.write_text(json.dumps({'policy_confirmations': [{'scope': APPROVAL_SCOPE,
            'content_binding': {'workbook_sha256': 'a' * 64,
                'catalog_canonical_sha256': hashlib.sha256(canonical_json(self.catalog)).hexdigest()}}]}))
        patcher = patch('build_icd11_dictionary_source.APPROVAL_PATH', approval)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_lookup_preserves_names_flags_and_coordinates_without_splitting(self):
        result = query(self.catalog, ['第1章', 'L1-A', 'A', 'A.0', 'A.0&X', 'a.0', 'A.0'], **self.options)
        self.assertEqual([r['status'] for r in result['results']],
                         ['non_coding_node'] * 3 + ['valid_code', 'not_in_catalog', 'not_in_catalog', 'valid_code'])
        self.assertEqual(result['results'][3]['name'], '合成有效码')
        self.assertEqual(result['results'][3]['source_coordinates'], 'S!A5:C5')
        self.assertFalse(result['production_ready'])

    def test_wrong_identity_invalid_queries_and_tampering_rejected(self):
        for options in (dict(self.options, code_system='other'), dict(self.options, version='other')):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, 'mismatch'):
                query(self.catalog, ['A.0'], **options)
        for codes in ([], [''], [' A.0'], ['A.0\n'], ['x' * 129], ['A'] * 1001, 'A.0'):
            with self.subTest(codes=str(codes)[:40]), self.assertRaises(ValueError):
                query(self.catalog, codes, **self.options)
        for field, value in (('valid_code', True), ('name', 'changed')):
            changed = deepcopy(self.catalog)
            changed['records'][0][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'binding mismatch'):
                query(changed, ['第1章'], **self.options)

    def test_strict_bounded_file_reading(self):
        path = self.root / 'catalog.json'
        path.write_bytes(canonical_json(self.catalog))
        self.assertEqual(read_catalog(path), self.catalog)
        with patch('query_icd11_catalog.MAX_CATALOG_BYTES', 1), self.assertRaises(ValueError):
            read_catalog(path)
        link = self.root / 'link'; link.symlink_to(path)
        with self.assertRaises(ValueError):
            read_catalog(link)
        path.write_text('{"records": [], "records": []}')
        with self.assertRaises(ValueError):
            read_catalog(path)
