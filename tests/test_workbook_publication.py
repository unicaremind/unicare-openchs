"""Exercise interrupted flat-file publication and cooperating readers."""
import json
import os
from pathlib import Path
import subprocess
import stat
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from workbook_publication import PENDING, publication_guard, publish_batch, recover_publication
import audit_rules
import profile_rules
import inspect_workbooks


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.out = self.root / 'out'
        self.staged = self.root / 'stage'
        self.out.mkdir()
        self.staged.mkdir()
        self.names = {'a.cells.jsonl', 'b.cells.jsonl'}
        self.artifacts = sorted(self.names) + ['README.md', 'inventory.json']
        for name in self.artifacts:
            (self.out / name).write_bytes(b'old\n')
        (self.out / 'unrelated.txt').write_bytes(b'keep\n')
        self.stage()

    def stage(self):
        for name in self.artifacts:
            (self.staged / name).write_bytes(b'new\n')

    def assert_readers_reject_incomplete(self):
        with patch.object(audit_rules, 'DATA', self.out), patch.object(profile_rules, 'DATA', self.out):
            for call in (lambda: audit_rules.load_rows({}), lambda: audit_rules.run(self.root / 'audit'), profile_rules.main):
                with self.subTest(reader=call), self.assertRaisesRegex(RuntimeError, 'incomplete workbook publication'):
                    call()
        self.assertFalse((self.root / 'audit').exists())

    def test_io_failure_restores_old_batch_and_removes_new_artifacts(self):
        (self.out / 'b.cells.jsonl').unlink()
        replace = Path.replace

        def fail(source, destination):
            if destination == self.out / 'README.md':
                raise OSError('injected disk failure')
            return replace(source, destination)

        with patch.object(Path, 'replace', fail), self.assertRaisesRegex(OSError, 'injected'):
            publish_batch(self.staged, self.out, self.names)
        self.assertEqual((self.out / 'a.cells.jsonl').read_bytes(), b'old\n')
        self.assertFalse((self.out / 'b.cells.jsonl').exists())
        self.assertEqual((self.out / 'inventory.json').read_bytes(), b'old\n')
        with publication_guard(self.out):
            self.assertFalse((self.out / PENDING).exists())
        self.assertEqual(list(self.out.glob('.xlsx-rollback-*')), [])
        self.stage()
        publish_batch(self.staged, self.out, self.names)
        with publication_guard(self.out):
            self.assertFalse((self.out / PENDING).exists())
            for name in self.artifacts:
                self.assertEqual((self.out / name).read_bytes(), b'new\n')
        self.assertEqual((self.out / 'unrelated.txt').read_bytes(), b'keep\n')

    def test_rollback_failure_keeps_marker_and_readers_blocked(self):
        replace = Path.replace

        def fail(source, destination):
            if source.parent == self.staged and destination.name == 'README.md':
                raise OSError('publication failure')
            if source.name == '.restore':
                raise OSError('recovery failure')
            return replace(source, destination)

        with patch.object(Path, 'replace', fail), self.assertRaisesRegex(RuntimeError, 'rollback failed'):
            publish_batch(self.staged, self.out, self.names)
        self.assert_readers_reject_incomplete()
        self.stage()
        publish_batch(self.staged, self.out, self.names)
        with publication_guard(self.out):
            self.assertEqual((self.out / 'inventory.json').read_bytes(), b'new\n')

    def test_failed_rebuild_does_not_unblock_an_already_incomplete_batch(self):
        (self.out / PENDING).write_bytes(b'Incomplete XLSX publication; rerun inspect_workbooks.py.\n')
        with self.assertRaisesRegex(ValueError, 'requires a full rebuild'):
            recover_publication(self.out)
        replace = Path.replace

        def fail(source, destination):
            if destination.name == 'README.md':
                raise OSError('injected failure')
            return replace(source, destination)

        with patch.object(Path, 'replace', fail), self.assertRaises(OSError):
            publish_batch(self.staged, self.out, self.names)
        self.assert_readers_reject_incomplete()

    def test_backup_failure_does_not_start_publication(self):
        with patch('workbook_publication.os.link', side_effect=OSError('backup unavailable')):
            with self.assertRaisesRegex(OSError, 'backup unavailable'):
                publish_batch(self.staged, self.out, self.names)
        with publication_guard(self.out):
            for name in self.artifacts:
                self.assertEqual((self.out / name).read_bytes(), b'old\n')
        self.assertEqual(list(self.out.glob('.xlsx-rollback-*')), [])

    def test_post_replace_sync_failure_restores_every_artifact(self):
        sync = os.fsync

        def fail(descriptor):
            if (stat.S_ISDIR(os.fstat(descriptor).st_mode) and
                    (self.out / 'inventory.json').read_bytes() == b'new\n'):
                raise OSError('cannot sync new batch')
            return sync(descriptor)

        with patch('workbook_publication.os.fsync', fail), self.assertRaisesRegex(OSError, 'cannot sync new batch'):
            publish_batch(self.staged, self.out, self.names)
        with publication_guard(self.out):
            for name in self.artifacts:
                self.assertEqual((self.out / name).read_bytes(), b'old\n')
        self.assertEqual(list(self.out.glob('.xlsx-rollback-*')), [])

    def crash_publish(self):
        code = '''
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from workbook_publication import publish_batch
original = Path.replace
def interrupted(source, destination):
    if destination.name == 'inventory.json':
        os._exit(23)
    return original(source, destination)
Path.replace = interrupted
publish_batch(Path(sys.argv[2]), Path(sys.argv[3]), {'a.cells.jsonl', 'b.cells.jsonl'})
'''
        result = subprocess.run([sys.executable, '-c', code, str(ROOT / 'scripts'),
                                 str(self.staged), str(self.out)], timeout=10, capture_output=True)
        self.assertEqual(result.returncode, 23, result.stderr)

    def test_process_exit_during_publication_leaves_readers_blocked(self):
        self.crash_publish()
        self.assertEqual((self.out / 'README.md').read_bytes(), b'new\n')
        self.assertEqual((self.out / 'inventory.json').read_bytes(), b'old\n')
        self.assert_readers_reject_incomplete()
        self.stage()
        publish_batch(self.staged, self.out, self.names)
        with publication_guard(self.out):
            self.assertEqual((self.out / 'inventory.json').read_bytes(), b'new\n')

    def test_recovery_can_resume_after_a_second_process_exit(self):
        (self.out / 'b.cells.jsonl').unlink()
        self.crash_publish()
        code = '''
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from workbook_publication import recover_publication
original = Path.replace
def interrupted(source, destination):
    if destination.name == 'a.cells.jsonl':
        os._exit(24)
    return original(source, destination)
Path.replace = interrupted
recover_publication(Path(sys.argv[2]))
'''
        result = subprocess.run([sys.executable, '-c', code, str(ROOT / 'scripts'), str(self.out)],
                                timeout=10, capture_output=True)
        self.assertEqual(result.returncode, 24, result.stderr)
        self.assertFalse((self.out / 'b.cells.jsonl').exists())
        self.assertEqual((self.out / 'README.md').read_bytes(), b'old\n')
        self.assert_readers_reject_incomplete()
        self.assertTrue(recover_publication(self.out))
        with publication_guard(self.out):
            for name in self.artifacts:
                if name != 'b.cells.jsonl':
                    self.assertEqual((self.out / name).read_bytes(), b'old\n')
        self.assertFalse((self.out / 'b.cells.jsonl').exists())
        self.assertFalse(recover_publication(self.out))
        self.assertEqual(list(self.out.glob('.xlsx-rollback-*')), [])

    def test_batch_startup_recovers_even_if_new_input_is_broken(self):
        self.crash_publish()
        broken = self.root / 'broken.xlsx'
        broken.write_bytes(b'broken archive')
        with self.assertRaises(zipfile.BadZipFile):
            inspect_workbooks.inspect_batch([broken], self.out)
        with publication_guard(self.out):
            for name in self.artifacts:
                self.assertEqual((self.out / name).read_bytes(), b'old\n')

    def test_cli_recovery_needs_no_workbook_inputs(self):
        self.crash_publish()
        destination = self.root / 'docs/rule-analysis'
        destination.parent.mkdir()
        self.out.rename(destination)
        with patch.object(inspect_workbooks, 'ROOT', self.root), patch('builtins.print') as output:
            inspect_workbooks.main(recover_only=True)
        self.assertEqual(json.loads(output.call_args.args[0]), {'recovered': True})
        with publication_guard(destination):
            self.assertEqual((destination / 'inventory.json').read_bytes(), b'old\n')

    def test_invalid_journals_never_modify_artifacts(self):
        self.crash_publish()
        marker = self.out / PENDING
        original = json.loads(marker.read_text())
        bad_path = dict(original, backup='../stage')
        bad_entry = json.loads(json.dumps(original))
        bad_entry['files'][0]['name'] = '../unrelated.txt'
        duplicate = json.loads(json.dumps(original))
        duplicate['files'].append(duplicate['files'][0])
        for journal in (bad_path, bad_entry, duplicate, dict(original, version=True)):
            with self.subTest(journal=journal):
                marker.write_text(json.dumps(journal))
                with self.assertRaises(ValueError):
                    recover_publication(self.out)
                self.assertEqual((self.out / 'a.cells.jsonl').read_bytes(), b'new\n')
                self.assertEqual((self.out / 'unrelated.txt').read_bytes(), b'keep\n')
        marker.write_bytes(b' ' * (64 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, 'byte limit'):
            recover_publication(self.out)
        self.assert_readers_reject_incomplete()

    def test_missing_backup_is_rejected_before_any_restore(self):
        self.crash_publish()
        journal = json.loads((self.out / PENDING).read_text())
        (self.out / journal['backup'] / 'a.cells.jsonl').unlink()
        with self.assertRaises(FileNotFoundError):
            recover_publication(self.out)
        self.assertEqual((self.out / 'README.md').read_bytes(), b'new\n')
        self.assert_readers_reject_incomplete()

    def test_directory_lock_coordinates_a_separate_process(self):
        code = '''
import sys
sys.path.insert(0, sys.argv[1])
from workbook_publication import publication_guard
try:
    with publication_guard(sys.argv[2], exclusive=sys.argv[3] == 'writer'):
        pass
except RuntimeError:
    sys.exit(17)
'''
        def attempt(mode):
            return subprocess.run([sys.executable, '-c', code, str(ROOT / 'scripts'),
                                   str(self.out), mode], timeout=10, capture_output=True)
        with publication_guard(self.out):
            self.assertEqual(attempt('reader').returncode, 0)
            self.assertEqual(attempt('writer').returncode, 17)
            with self.assertRaisesRegex(RuntimeError, 'publication busy'):
                publish_batch(self.staged, self.out, self.names)
            self.assertFalse((self.out / PENDING).exists())
        with publication_guard(self.out, exclusive=True):
            self.assertEqual(attempt('reader').returncode, 17)
            self.assertEqual(attempt('writer').returncode, 17)
        self.assertEqual(attempt('writer').returncode, 0)
        for name in self.artifacts:
            self.assertEqual((self.out / name).read_bytes(), b'old\n')

    def test_audit_rejects_stale_manifest_from_before_a_publication(self):
        old = {'file': 'a.xlsx', 'sha256': 'old', 'sheets': []}
        current = dict(old, sha256='new')
        (self.out / 'inventory.json').write_text(json.dumps([current]))
        record = {'sheet': 'ADRG', 'cell': 'A1', 'value': 'new value'}
        (self.out / 'a.cells.jsonl').write_text(json.dumps(record) + '\n')
        with patch.object(audit_rules, 'DATA', self.out):
            with self.assertRaisesRegex(ValueError, 'stale workbook inventory'):
                audit_rules.load_rows(old)
            self.assertEqual(audit_rules.load_rows(current)[('ADRG', 1)]['A'], 'new value')
