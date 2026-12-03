import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from init_icd11_decisions import init_decisions


class ICD11DecisionInitTests(unittest.TestCase):
    def test_initializes_pending_hash_bound_records(self):
        edge = {'parent': 'L1-A', 'child': 'A.0', 'basis': 'dotted_base_candidate',
                'status': 'pending_business_review', 'source_coordinates': 'S!A2:C2'}
        records = init_decisions([edge], 'a' * 64)
        self.assertEqual(records[0]['status'], 'pending')
        self.assertEqual(records[0]['source_sha256'], 'a' * 64)
        self.assertFalse(any(key == 'approved' for key in records[0]))

    def test_duplicate_edges_fail_closed(self):
        edge = {'parent': 'L1-A', 'child': 'A.0', 'basis': 'ordered_marker_scope',
                'status': 'pending_business_review', 'source_coordinates': 'S!A2:C2'}
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            init_decisions([edge, edge], 'a' * 64)

    def test_dotted_candidate_uses_same_child_marker_batch(self):
        edges = [
            {'parent': 'L2-A', 'child': 'A.0', 'basis': 'ordered_marker_scope',
             'status': 'pending_business_review', 'source_coordinates': 'S!A2:C2'},
            {'parent': 'A', 'child': 'A.0', 'basis': 'dotted_base_candidate',
             'status': 'pending_business_review', 'source_coordinates': 'S!A3:C3'},
        ]
        records = init_decisions(edges, 'a' * 64)
        self.assertEqual({record['batch_id'] for record in records}, {'L2-A-001'})

    def test_batch_numbers_follow_stable_sorted_chunks(self):
        edges = [
            {'parent': 'L1-A', 'child': f'A.{n:03d}', 'basis': 'ordered_marker_scope',
             'status': 'pending_business_review', 'source_coordinates': f'S!A{n}:C{n}'}
            for n in range(3)
        ]
        records = init_decisions(edges, 'a' * 64, max_batch=2)
        self.assertEqual([r['batch_id'] for r in records], ['L1-A-001', 'L1-A-001', 'L1-A-002'])
