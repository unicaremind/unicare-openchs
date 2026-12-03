import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from audit_icd11_hierarchy import audit


class ICD11HierarchyAuditTests(unittest.TestCase):
    def test_audit_reports_acyclic_multi_parent_candidates(self):
        catalog = {'source_sha256': 'a' * 64, 'records': [{'code': code} for code in ('A', 'B', 'C')]}
        edges = [
            {'parent': 'A', 'child': 'B', 'basis': 'ordered_marker_scope', 'status': 'pending_business_review', 'source_coordinates': 'S!A2:C2'},
            {'parent': 'A', 'child': 'C', 'basis': 'ordered_marker_scope', 'status': 'pending_business_review', 'source_coordinates': 'S!A3:C3'},
            {'parent': 'B', 'child': 'C', 'basis': 'dotted_base_candidate', 'status': 'pending_business_review', 'source_coordinates': 'S!A4:C4'},
        ]
        report = audit(catalog, edges)
        self.assertTrue(report['acyclic'])
        self.assertEqual(report['edge_count'], 3)
        self.assertEqual(report['multi_parent_node_count'], 1)
        self.assertEqual(report['multi_parent_basis_counts'], {'dotted_base_candidate+ordered_marker_scope': 1})
        self.assertEqual(report['multi_parent_level_counts'], {})
        self.assertFalse(report['executable'])

    def test_cycle_is_rejected(self):
        catalog = {'records': [{'code': code} for code in ('A', 'B')]}
        edges = [
            {'parent': 'A', 'child': 'B', 'basis': 'ordered_marker_scope', 'status': 'pending_business_review', 'source_coordinates': 'S!A2:C2'},
            {'parent': 'B', 'child': 'A', 'basis': 'ordered_marker_scope', 'status': 'pending_business_review', 'source_coordinates': 'S!A3:C3'},
        ]
        with self.assertRaisesRegex(ValueError, 'cycle'):
            audit(catalog, edges)
