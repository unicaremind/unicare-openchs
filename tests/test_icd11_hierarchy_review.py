import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from review_icd11_hierarchy import propose


class ICD11HierarchyReviewTests(unittest.TestCase):
    def test_candidates_are_pending_and_non_executable(self):
        catalog = {'source_sha256': 'a' * 64, 'records': [
            {'code': 'L1-1A0', 'kind': 'level_marker', 'source_coordinates': 'S!A2:C2'},
            {'code': '1A03', 'kind': 'code', 'source_coordinates': 'S!A3:C3'},
            {'code': '1A03.0', 'kind': 'code', 'source_coordinates': 'S!A4:C4'},
            {'code': 'L2-1A1', 'kind': 'level_marker', 'source_coordinates': 'S!A5:C5'},
            {'code': '1A10', 'kind': 'code', 'source_coordinates': 'S!A6:C6'},
        ]}
        report = propose(catalog)
        self.assertFalse(report['executable'])
        self.assertEqual(report['status'], 'pending_business_review')
        self.assertTrue(all(edge['status'] == 'pending_business_review' for edge in report['edges']))
        self.assertIn({'parent': '1A03', 'child': '1A03.0',
                       'source_coordinates': 'S!A4:C4', 'basis': 'dotted_base_candidate',
                       'status': 'pending_business_review'}, report['edges'])

    def test_chapter_resets_marker_scope(self):
        catalog = {'source_sha256': 'b' * 64, 'records': [
            {'code': 'L1-A', 'kind': 'level_marker', 'source_coordinates': 'S!A2:C2'},
            {'code': 'A00', 'kind': 'code', 'source_coordinates': 'S!A3:C3'},
            {'code': '第2章', 'kind': 'chapter', 'source_coordinates': 'S!A4:C4'},
            {'code': 'B00', 'kind': 'code', 'source_coordinates': 'S!A5:C5'},
        ]}
        report = propose(catalog)
        self.assertEqual([(e['parent'], e['child']) for e in report['edges']], [('L1-A', 'A00')])
