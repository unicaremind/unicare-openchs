"""DIP profiler inputs must be bounded and tied to their consumed bytes."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from dip_audit_io import read_audit_rows, read_policy
from bounded_json import JSONBudget, bounded_json_loads
import profile_dip_auxiliary
import profile_dip_tables
from dip_audit_output import write_jsonl, write_text


class DIPAuditInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.audit = self.root / 'rows.jsonl'
        self.policy = self.root / 'policy.json'
        self.row = {'id': 'DIP:六、基层病种:3', 'system': 'DIP', 'kind': 'rule',
                    'source': {'sheet': '六、基层病种', 'row': 3, 'workbook': 'fixture.xlsx',
                               'sha256': 'a' * 64, 'cells': ['A3']}, 'raw': {'A': '诊断'}}
        self.line = (json.dumps(self.row, ensure_ascii=False) + '\n').encode('utf-8')

    def test_exact_byte_boundary_and_hash_include_unselected_records(self):
        other = (json.dumps(dict(self.row, system='DRG'), ensure_ascii=False) + '\n').encode()
        data = self.line + other
        self.audit.write_bytes(data)
        with patch('dip_audit_io.MAX_AUDIT_BYTES', len(data)):
            rows, digest = read_audit_rows(self.audit, lambda row: row['system'] == 'DIP')
        self.assertEqual(rows, [self.row])
        self.assertEqual(digest, hashlib.sha256(data).hexdigest())
        policy_bytes = b'{ "status" : "draft" }\n'
        self.policy.write_bytes(policy_bytes)
        with patch('dip_audit_io.MAX_POLICY_BYTES', len(policy_bytes)):
            policy, digest = read_policy(self.policy)
        self.assertEqual(policy, {'status': 'draft'})
        self.assertEqual(digest, hashlib.sha256(policy_bytes).hexdigest())

    def test_byte_line_row_and_cumulative_token_limits(self):
        self.audit.write_bytes(self.line * 2)
        budget = JSONBudget()
        bounded_json_loads(self.line, budget=budget)
        for name, limit in [('MAX_AUDIT_BYTES', len(self.line * 2) - 1),
                            ('MAX_AUDIT_LINE_BYTES', len(self.line) - 1),
                            ('MAX_AUDIT_ROWS', 1), ('MAX_AUDIT_TOKENS', budget.tokens)]:
            with self.subTest(limit=name), patch('dip_audit_io.' + name, limit):
                with self.assertRaisesRegex(ValueError, 'resource limit'):
                    read_audit_rows(self.audit, lambda row: False)
        self.policy.write_bytes(b'{"status":"draft"}')
        with patch('dip_audit_io.MAX_POLICY_BYTES', 4), self.assertRaisesRegex(ValueError, 'resource limit'):
            read_policy(self.policy)
        with patch('dip_audit_io.MAX_SELECTED_ROWS', 1), self.assertRaisesRegex(ValueError, 'selected rows'):
            read_audit_rows(self.audit, lambda row: True)

    def test_strict_decoding_even_for_rows_that_would_be_filtered_out(self):
        invalid = [b'{"system":"DRG","system":"DIP"}\n', b'{"number":NaN}\n', b'\xff\n',
                   b'\n', b'[]\n', b'[' * 33 + b'0' + b']' * 33,
                   json.dumps(dict(self.row, source=dict(self.row['source'], row=True))).encode()]
        for data in invalid:
            with self.subTest(data=data[:40]):
                self.audit.write_bytes(data)
                with self.assertRaises(ValueError):
                    read_audit_rows(self.audit, lambda row: False)
        for data in (b'{"status":"draft","status":"verified"}', b'{"value":Infinity}', b'[]'):
            with self.subTest(policy=data):
                self.policy.write_bytes(data)
                with self.assertRaises(ValueError):
                    read_policy(self.policy)

    def test_symlinks_and_fifos_fail_before_reading(self):
        self.audit.write_bytes(self.line)
        link = self.root / 'linked.jsonl'
        link.symlink_to(self.audit)
        fifo = self.root / 'fifo.jsonl'
        os.mkfifo(fifo)
        for path in (link, fifo):
            with self.subTest(path=path.name):
                with self.assertRaises(ValueError):
                    read_audit_rows(path, lambda row: True)
                with self.assertRaises(ValueError):
                    read_policy(path)

    def test_both_profilers_reject_bad_audit_before_extraction_or_ledger_write(self):
        self.audit.write_bytes(b'{"system":"DIP","system":"DRG"}\n')
        self.policy.write_bytes((ROOT / 'docs/rule-analysis/dip-table-policy.draft.json').read_bytes())
        ledger = self.root / 'ledger.jsonl'
        ledger.write_bytes(b'previous evidence\n')
        for module, call in [(profile_dip_tables, lambda: profile_dip_tables.profile_tables(
                self.root / 'fixture.xlsx', self.audit, self.policy, ledger)),
                (profile_dip_auxiliary, lambda: profile_dip_auxiliary.profile(
                    self.root / 'fixture.xlsx', self.audit, ledger))]:
            with self.subTest(module=module.__name__), patch.object(module, 'inspect') as extract:
                with self.assertRaisesRegex(ValueError, 'duplicate'):
                    call()
                extract.assert_not_called()
                self.assertEqual(ledger.read_bytes(), b'previous evidence\n')

    def test_auxiliary_hash_tracks_decoded_bytes_after_audit_replacement(self):
        self.audit.write_bytes(self.line)
        def extract(workbook, directory):
            cell = {'sheet': self.row['source']['sheet'], 'cell': 'A3', 'value': '诊断'}
            (directory / 'fixture.cells.jsonl').write_text(json.dumps(cell) + '\n')
            self.audit.write_text('changed after input decoding')
            return {'sha256': self.row['source']['sha256']}
        with patch.object(profile_dip_auxiliary, 'inspect', side_effect=extract):
            report = profile_dip_auxiliary.profile(self.root / 'fixture.xlsx', self.audit, self.root / 'ledger.jsonl')
        self.assertEqual(report['audit_rows_sha256'], hashlib.sha256(self.line).hexdigest())
        self.assertEqual(report['source_rows'], 1)
        self.assertFalse(report['production_ready'])

    def test_atomic_output_budget_and_failure_preserve_previous(self):
        path = self.root / 'ledger.jsonl'
        path.write_bytes(b'previous ledger\n')
        with patch('dip_audit_output.MAX_LEDGER_BYTES', 4):
            with self.assertRaisesRegex(ValueError, 'ledger bytes'):
                write_jsonl(path, ['too large'])
        self.assertEqual(path.read_bytes(), b'previous ledger\n')
        self.assertEqual(list(self.root.glob('.dip-output-*')), [])
        path.write_bytes(b'old summary\n')
        with patch('dip_audit_output.MAX_SUMMARY_BYTES', 4):
            with self.assertRaisesRegex(ValueError, 'summary bytes'):
                write_text(path, 'too large')
        self.assertEqual(path.read_bytes(), b'old summary\n')

    def test_atomic_output_hash_is_exact_written_bytes(self):
        path = self.root / 'ledger.jsonl'
        digest, size = write_jsonl(path, ['诊断', '第二行'])
        self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(size, path.stat().st_size)

    def test_output_closes_created_descriptor_on_success_and_failure(self):
        real_mkstemp = tempfile.mkstemp
        def broken_records():
            yield 'first'
            raise RuntimeError('generator failed')
        scenarios = (
            ('summary', lambda path: write_text(path, 'new'), None),
            ('ledger', lambda path: write_jsonl(path, ['new']), None),
            ('budget', lambda path: write_text(path, 'new', limit=1), ValueError),
            ('encoding', lambda path: write_text(path, '\ud800'), UnicodeEncodeError),
            ('generator', lambda path: write_jsonl(path, broken_records()), RuntimeError),
        )
        for name, write, error in scenarios:
            with self.subTest(name=name):
                created = []
                def track(*args, **kwargs):
                    result = real_mkstemp(*args, **kwargs)
                    created.append(result[0])
                    return result
                path = self.root / 'output'
                path.write_bytes(b'previous')
                try:
                    with patch('dip_audit_output.tempfile.mkstemp', side_effect=track):
                        if error:
                            with self.assertRaises(error):
                                write(path)
                            self.assertEqual(path.read_bytes(), b'previous')
                        else:
                            write(path)
                    self.assertEqual(len(created), 1)
                    with self.assertRaises(OSError):
                        os.fstat(created[0])
                    self.assertEqual(list(self.root.glob('.dip-output-*')), [])
                finally:
                    # Keep a regression failure from leaking into other tests.
                    for descriptor in created:
                        try:
                            os.close(descriptor)
                        except OSError:
                            pass

    def test_output_closes_descriptor_when_file_sync_fails(self):
        created = []
        real_mkstemp = tempfile.mkstemp
        def track(*args, **kwargs):
            result = real_mkstemp(*args, **kwargs);created.append(result[0]);return result
        path = self.root / 'output';path.write_bytes(b'previous')
        try:
            with patch('dip_audit_output.tempfile.mkstemp', side_effect=track), \
                 patch('dip_audit_output.os.fsync', side_effect=OSError('synthetic fsync failure')):
                with self.assertRaisesRegex(OSError, 'synthetic fsync failure'):
                    write_text(path, 'new')
            self.assertEqual(path.read_bytes(), b'previous')
            self.assertEqual(list(self.root.glob('.dip-output-*')), [])
            self.assertEqual(len(created), 1)
            with self.assertRaises(OSError):
                os.fstat(created[0])
        finally:
            for descriptor in created:
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    def test_stream_creation_failure_closes_raw_descriptor(self):
        created = []
        real_mkstemp = tempfile.mkstemp
        def track(*args, **kwargs):
            result = real_mkstemp(*args, **kwargs);created.append(result[0]);return result
        path = self.root / 'output';path.write_bytes(b'previous')
        try:
            with patch('dip_audit_output.tempfile.mkstemp', side_effect=track), \
                 patch('dip_audit_output.os.fdopen', side_effect=OSError('stream creation failed')):
                with self.assertRaisesRegex(OSError, 'stream creation failed'):
                    write_text(path, 'new')
            self.assertEqual(path.read_bytes(), b'previous')
            self.assertEqual(list(self.root.glob('.dip-output-*')), [])
            self.assertEqual(len(created), 1)
            with self.assertRaises(OSError):
                os.fstat(created[0])
        finally:
            for descriptor in created:
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    def test_replace_and_post_replace_sync_failures_preserve_phase_boundary(self):
        real_fsync = os.fsync
        for stage in ('replace', 'published_file_sync', 'directory_sync'):
            with self.subTest(stage=stage):
                path = self.root / 'output';path.write_bytes(b'previous')
                synced = []
                def sync(descriptor):
                    synced.append(descriptor)
                    fail_at = {'published_file_sync': 2, 'directory_sync': 3}.get(stage)
                    if len(synced) == fail_at:
                        raise OSError('synthetic '+stage)
                    return real_fsync(descriptor)
                if stage == 'replace':
                    failure = patch('dip_audit_output.Path.replace', side_effect=OSError('synthetic replace'))
                else:
                    failure = patch('dip_audit_output.os.fsync', side_effect=sync)
                with failure, self.assertRaisesRegex(OSError, 'synthetic '+stage):
                    write_text(path, 'new')
                # Once replace succeeds, sync failure cannot promise rollback.
                self.assertEqual(path.read_bytes(), b'previous' if stage == 'replace' else b'new')
                self.assertEqual(list(self.root.glob('.dip-output-*')), [])
                for descriptor in set(synced):
                    with self.assertRaises(OSError):
                        os.fstat(descriptor)
