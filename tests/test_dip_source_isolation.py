"""Verify real DIP source callers use the limited XLSX worker."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from inspect_workbooks import inspect_source_isolated
from profile_dip_tables import profile_tables
from profile_dip_auxiliary import profile


class DIPSourceIsolationTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / 'docs/304d49bda67940e89dd9e401b01ae672.xlsx').exists(), 'requires local DIP workbook')
    def test_official_table_ledger_and_counts_remain_unchanged(self):
        expected = json.loads((ROOT / 'docs/rule-analysis/dip-table-compile-summary.json').read_text())
        with tempfile.TemporaryDirectory() as directory:
            result = profile_tables(ROOT / 'docs/304d49bda67940e89dd9e401b01ae672.xlsx',
                                    ROOT / 'docs/rule-analysis/audit/rows.jsonl',
                                    ROOT / 'docs/rule-analysis/dip-table-policy.draft.json',
                                    Path(directory) / 'ledger.jsonl')
        for field in ('source_sha256', 'audit_rows_sha256', 'policy_sha256', 'source_rows', 'lowered_candidates', 'not_lowered',
                      'counts_by_sheet', 'ledger_sha256', 'production_ready'):
            with self.subTest(field=field):
                self.assertEqual(result[field], expected[field])

    @unittest.skipUnless((ROOT / 'docs/304d49bda67940e89dd9e401b01ae672.xlsx').exists(), 'requires local DIP workbook')
    def test_actual_profilers_propagate_worker_timeout_without_replacing_ledgers(self):
        workbook = ROOT / 'docs/304d49bda67940e89dd9e401b01ae672.xlsx'
        audit = ROOT / 'docs/rule-analysis/audit/rows.jsonl'
        policy = ROOT / 'docs/rule-analysis/dip-table-policy.draft.json'
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / 'ledger.jsonl'
            for name, call in [('tables', lambda: profile_tables(workbook, audit, policy, ledger)),
                               ('auxiliary', lambda: profile(workbook, audit, ledger))]:
                with self.subTest(caller=name), patch('inspect_workbooks.MAX_WORKER_WALL_SECONDS', 0.001):
                    ledger.write_bytes(b'previous verified ledger\n')
                    with self.assertRaisesRegex(RuntimeError, 'wall-clock limit'):
                        call()
                    self.assertEqual(ledger.read_bytes(), b'previous verified ledger\n')

    def test_isolated_metadata_is_bounded_and_identity_checked(self):
        workbook = Path('fixture.xlsx')
        report = {'file': workbook.name, 'sha256': 'a' * 64, 'sheets': []}
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            def extract(paths, target):
                (target / 'inventory.json').write_bytes(payload)
            payload = json.dumps([report]).encode()
            with patch('inspect_workbooks.inspect_isolated', side_effect=extract):
                with patch('inspect_workbooks.MAX_SOURCE_REPORT_BYTES', len(payload)):
                    self.assertEqual(inspect_source_isolated(workbook, out), report)
                with patch('inspect_workbooks.MAX_SOURCE_REPORT_BYTES', len(payload) - 1):
                    with self.assertRaisesRegex(ValueError, 'source report bytes'):
                        inspect_source_isolated(workbook, out)
                for invalid in ([], [dict(report, file='different.xlsx')], [dict(report, sha256='bad')]):
                    with self.subTest(report=invalid):
                        payload = json.dumps(invalid).encode()
                        with self.assertRaises(ValueError):
                            inspect_source_isolated(workbook, out)
                payload = b'[{"file":"fixture.xlsx","file":"fixture.xlsx"}]'
                with self.assertRaisesRegex(ValueError, 'duplicate'):
                    inspect_source_isolated(workbook, out)

    def test_table_report_keeps_verified_snapshot_hash_after_source_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workbook, audit, policy_path, ledger = (root / name for name in
                                                   ('fixture.xlsx', 'rows.jsonl', 'policy.json', 'ledger.jsonl'))
            original = b'synthetic verified snapshot'
            source_hash = hashlib.sha256(original).hexdigest()
            workbook.write_bytes(original)
            audit.write_text('')
            policy = json.loads((ROOT / 'docs/rule-analysis/dip-table-policy.draft.json').read_text())
            policy['source_sha256'] = source_hash
            policy_path.write_text(json.dumps(policy))
            audit_hash = hashlib.sha256(audit.read_bytes()).hexdigest()
            policy_hash = hashlib.sha256(policy_path.read_bytes()).hexdigest()
            def extract(path, target):
                (target / 'fixture.cells.jsonl').write_text('')
                path.write_bytes(b'source replaced after extraction')
                audit.write_bytes(b'audit replaced after decoding')
                policy_path.write_bytes(b'policy replaced after decoding')
                return {'sha256': source_hash}
            with patch('profile_dip_tables.inspect', side_effect=extract):
                result = profile_tables(workbook, audit, policy_path, ledger)
            self.assertEqual(result['source_sha256'], source_hash)
            self.assertEqual(result['audit_rows_sha256'], audit_hash)
            self.assertEqual(result['policy_sha256'], policy_hash)
            self.assertNotEqual(result['source_sha256'], hashlib.sha256(workbook.read_bytes()).hexdigest())
            self.assertFalse(result['production_ready'])
