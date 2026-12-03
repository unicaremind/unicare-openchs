import unittest
import json
import hashlib
import tempfile
from copy import deepcopy
from unittest.mock import patch
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from build_icd11_dictionary_source import build, APPROVAL_SCOPE
from artifact_hash import canonical_json


class ICD11SourceBuildTests(unittest.TestCase):
    def approve(self, catalog, edges):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'approval.json'
        path.write_text(json.dumps({'policy_confirmations': [{
            'scope': APPROVAL_SCOPE,
            'content_binding': {
                'workbook_sha256': catalog['source_sha256'],
                'catalog_canonical_sha256': hashlib.sha256(canonical_json(catalog)).hexdigest(),
                'edges_canonical_sha256': hashlib.sha256(canonical_json(edges)).hexdigest(),
            }}]}))
        patcher = patch('build_icd11_dictionary_source.APPROVAL_PATH', path)
        patcher.start()
        self.addCleanup(patcher.stop)
        return path

    def test_owner_policy_materializes_explicit_multi_parent_source(self):
        catalog = {'code_system': 'ICD-11-MMS', 'source_sha256': 'a' * 64, 'records': [
            {'code': 'L1-A', 'kind': 'level_marker', 'source_coordinates': 'S!A2:C2'},
            {'code': 'A', 'kind': 'code', 'source_coordinates': 'S!A3:C3'},
            {'code': 'A.0', 'kind': 'code', 'source_coordinates': 'S!A4:C4'},
        ]}
        edges = [
            {'parent': 'L1-A', 'child': 'A.0', 'source_coordinates': 'S!A4:C4', 'status': 'pending_business_review'},
            {'parent': 'A', 'child': 'A.0', 'source_coordinates': 'S!A4:C4', 'status': 'pending_business_review'},
        ]
        self.approve(catalog, edges)
        source = build(catalog, edges)
        node = next(n for n in source['dictionaries']['diagnosis']['nodes'] if n['code'] == 'A.0')
        self.assertEqual(node['parents'], ['A', 'L1-A'])
        self.assertEqual(source['dictionaries']['diagnosis']['version'], 'snapshot:' + 'a' * 64)

    def test_non_pending_edges_are_rejected(self):
        catalog = {'code_system': 'ICD-11-MMS', 'source_sha256': 'a' * 64,
                   'records': [{'code': 'A', 'kind': 'code', 'source_coordinates': 'S!A1:C1'}]}
        edges = [{'parent': 'A', 'child': 'A', 'source_coordinates': 'S!A1:C1', 'status': 'approved'}]
        self.approve(catalog, edges)
        with self.assertRaisesRegex(ValueError, 'pending'):
            build(catalog, edges)

    def test_changed_content_cannot_reuse_approval(self):
        catalog = {'code_system': 'ICD-11-MMS', 'source_sha256': 'a' * 64,
                   'records': [{'code': 'A', 'kind': 'code', 'source_coordinates': 'S!A1:C1'},
                               {'code': 'B', 'kind': 'code', 'source_coordinates': 'S!A2:C2'}]}
        edges = [{'parent': 'A', 'child': 'B', 'source_coordinates': 'S!A2:C2',
                  'basis': 'ordered_marker_scope', 'status': 'pending_business_review'}]
        approval = self.approve(catalog, edges)
        for change in ('hash', 'coordinate', 'code', 'duplicate_node', 'drop_edge', 'reverse_edge', 'basis'):
            altered, changed_edges = deepcopy(catalog), deepcopy(edges)
            if change == 'hash': altered['source_sha256'] = 'b' * 64
            if change == 'coordinate': altered['records'][0]['source_coordinates'] = 'S!A99:C99'
            if change == 'code': altered['records'][0]['code'] = 'C'
            if change == 'duplicate_node': altered['records'].append(altered['records'][0])
            if change == 'drop_edge': changed_edges.clear()
            if change == 'reverse_edge': changed_edges[0].update(parent='B', child='A')
            if change == 'basis': changed_edges[0]['basis'] = 'dotted_base_candidate'
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'binding mismatch'):
                build(altered, changed_edges)
        approval.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'missing or ambiguous'):
            build(catalog, edges)
