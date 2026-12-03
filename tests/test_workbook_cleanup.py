"""Owned orphan cleanup must preserve live workers and recovery material."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from workbook_publication import cleanup_temporary, recover_publication, PENDING, _mark_temporary
import inspect_workbooks


class CleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.out = self.root / 'docs/rule-analysis'
        self.out.mkdir(parents=True)
        (self.out / 'inventory.json').write_bytes(b'published evidence\n')

    def orphan(self, kind='batch'):
        directory = Path(tempfile.mkdtemp(dir=self.out, prefix=f'.xlsx-{kind}-'))
        _mark_temporary(directory, kind)
        return directory

    def test_worker_lease_survives_supervisor_exit(self):
        supervisor_code = '''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from workbook_publication import batch_directory
with batch_directory(Path(sys.argv[2])) as directory:
    print(directory, flush=True)
    sys.stdin.read()
'''
        worker_code = '''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import inspect_workbooks
def hold(*args):
    print('leased', flush=True)
    sys.stdin.read()
    return []
inspect_workbooks._generate_batch = hold
inspect_workbooks.generate_batch([], Path(sys.argv[2]))
'''
        def start(code, directory):
            return subprocess.Popen([sys.executable, '-c', code, str(ROOT / 'scripts'), str(directory)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        supervisor = start(supervisor_code, self.out)
        worker = None
        try:
            name = supervisor.stdout.readline().strip()
            self.assertTrue(name)
            staged = Path(name)
            self.assertEqual(cleanup_temporary(self.out)['active'], 1)
            worker = start(worker_code, staged)
            self.assertEqual(worker.stdout.readline().strip(), 'leased')
            supervisor.kill()
            supervisor.wait(timeout=5)
            self.assertEqual(cleanup_temporary(self.out)['active'], 1)
            self.assertTrue(staged.exists())
            worker.kill()
            worker.wait(timeout=5)
            self.assertEqual(cleanup_temporary(self.out)['removed'], [staged.name])
            self.assertFalse(staged.exists())
            self.assertEqual((self.out / 'inventory.json').read_bytes(), b'published evidence\n')
        finally:
            for process in (supervisor, worker):
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    process.communicate(timeout=5)

    def test_cleanup_preserves_foreign_and_unexpected_contents(self):
        orphan = self.orphan()
        (orphan / 'a.cells.jsonl').write_text('staged')
        foreign = Path(tempfile.mkdtemp(dir=self.out, prefix='.xlsx-batch-'))
        (foreign / 'personal.txt').write_text('keep')
        altered = self.orphan()
        (altered / 'personal.txt').write_text('keep')
        nested = self.orphan()
        (nested / 'nested').mkdir()
        linked = self.out / '.xlsx-batch-abcdefgh'
        linked.symlink_to(foreign, target_is_directory=True)
        member_link = self.orphan()
        (member_link / 'a.cells.jsonl').symlink_to(self.out / 'inventory.json')
        with patch.object(inspect_workbooks, 'ROOT', self.root), patch('builtins.print') as output:
            inspect_workbooks.main(cleanup_only=True)
        result = json.loads(output.call_args.args[0])
        self.assertEqual(result['removed'], [orphan.name])
        self.assertEqual(result['unmanaged'], 5)
        for directory in (foreign, altered, nested, linked, member_link):
            self.assertTrue(directory.exists())
        self.assertEqual((foreign / 'personal.txt').read_text(), 'keep')

    def test_pending_recovery_backup_is_never_cleaned(self):
        self.crash_publish('inventory.json')
        journal = json.loads((self.out / PENDING).read_text())
        backup = self.out / journal['backup']
        orphan = self.orphan()
        result = cleanup_temporary(self.out)
        self.assertEqual(result['removed'], [orphan.name])
        self.assertEqual(result['recovery'], 1)
        self.assertTrue(backup.is_dir())
        self.assertTrue(recover_publication(self.out))
        self.assertEqual((self.out / 'inventory.json').read_bytes(), b'published evidence\n')

    def crash_publish(self, stop):
        staged = self.root / 'staged'
        staged.mkdir()
        for name in ('a.cells.jsonl', 'README.md', 'inventory.json'):
            (staged / name).write_bytes(b'new\n')
        code = '''
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from workbook_publication import publish_batch
original = Path.replace
def interrupted(source, destination):
    if destination.name == sys.argv[4]:
        os._exit(23)
    return original(source, destination)
Path.replace = interrupted
publish_batch(Path(sys.argv[2]), Path(sys.argv[3]), {'a.cells.jsonl'})
'''
        result = subprocess.run([sys.executable, '-c', code, str(ROOT / 'scripts'), str(staged), str(self.out), stop],
                                timeout=10, capture_output=True)
        self.assertEqual(result.returncode, 23, result.stderr)

    def test_pre_journal_crash_backup_can_be_cleaned(self):
        self.crash_publish(PENDING)
        self.assertFalse((self.out / PENDING).exists())
        result = cleanup_temporary(self.out)
        self.assertEqual(len(result['removed']), 1)
        self.assertTrue(result['removed'][0].startswith('.xlsx-rollback-'))
        self.assertEqual((self.out / 'inventory.json').read_bytes(), b'published evidence\n')

    def test_uncertain_marker_and_scan_limit_prevent_deletion(self):
        orphan = self.orphan()
        for marker in ('{bad JSON', 'Incomplete XLSX publication; rerun inspect_workbooks.py.\n'):
            with self.subTest(marker=marker):
                (self.out / PENDING).write_text(marker)
                with self.assertRaises(ValueError):
                    cleanup_temporary(self.out)
                self.assertTrue(orphan.exists())
        (self.out / PENDING).unlink()
        with patch('workbook_publication.MAX_CLEANUP_ENTRIES', 1):
            with self.assertRaisesRegex(ValueError, 'entry limit'):
                cleanup_temporary(self.out)
        self.assertTrue(orphan.exists())
