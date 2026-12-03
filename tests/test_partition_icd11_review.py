import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from partition_icd11_review import partition


class ICD11ReviewPartitionTests(unittest.TestCase):
    def test_partitions_stably_and_keeps_batches_non_executable(self):
        edges = [
            {'parent': 'L1-A', 'child': f'A.{n}', 'basis': 'ordered_marker_scope',
             'status': 'pending_business_review', 'source_coordinates': f'S!A{n}:C{n}'}
            for n in range(3)
        ]
        report = partition(edges, max_batch=2)
        self.assertEqual(report['batch_count'], 2)
        self.assertEqual([b['batch_id'] for b in report['batches']], ['L1-A-001', 'L1-A-002'])
        self.assertTrue(all(not b['executable'] for b in report['batches']))
        self.assertEqual(report['edge_count'], 3)

    def test_ignores_levels_outside_requested_scope(self):
        edge = {'parent': 'L3-A', 'child': 'A.0', 'status': 'pending_business_review',
                'source_coordinates': 'S!A1:C1'}
        self.assertEqual(partition([edge])['batch_count'], 0)
