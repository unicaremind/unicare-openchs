import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from validate_icd11_decisions import validate


class ICD11DecisionTests(unittest.TestCase):
    def setUp(self):
        self.edge = {'parent': 'L1-A', 'child': 'A.0', 'basis': 'dotted_base_candidate',
                     'source_coordinates': 'S!A2:C2', 'status': 'pending_business_review'}

    def test_pending_decision_is_valid_but_not_executable(self):
        decision = {'source_sha256': 'a' * 64, 'batch_id': 'L1-A-001', 'parent': 'L1-A',
                    'child': 'A.0', 'source_coordinates': 'S!A2:C2', 'basis': 'dotted_base_candidate',
                    'status': 'pending'}
        report = validate([self.edge], [decision], 'a' * 64)
        self.assertEqual(report['counts']['pending'], 1)
        self.assertFalse(report['executable'])

    def test_approval_requires_reviewer_evidence_and_rationale(self):
        decision = {'source_sha256': 'a' * 64, 'batch_id': 'L1-A-001', 'parent': 'L1-A',
                    'child': 'A.0', 'source_coordinates': 'S!A2:C2', 'status': 'approved'}
        report = validate([self.edge], [decision], 'a' * 64)
        self.assertEqual(report['counts']['invalid'], 1)

    def test_hash_and_edge_binding_fail_closed(self):
        decision = {'source_sha256': 'b' * 64, 'batch_id': 'L1-A-001', 'parent': 'L1-A',
                    'child': 'A.0', 'source_coordinates': 'S!A2:C2', 'status': 'pending'}
        report = validate([self.edge], [decision], 'a' * 64)
        self.assertEqual(report['counts']['invalid'], 1)

    def test_batch_binding_is_checked(self):
        decision = {'source_sha256': 'a' * 64, 'batch_id': 'L1-A-999', 'parent': 'L1-A',
                    'child': 'A.0', 'source_coordinates': 'S!A2:C2', 'status': 'pending'}
        report = validate([self.edge], [decision], 'a' * 64)
        self.assertEqual(report['records'][0]['error'], 'BATCH_BINDING_MISMATCH')
