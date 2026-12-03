"""Raw package limits and compatibility of content hashing."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from package_io import MAX_FILE_BYTES, read_package_files
from bounded_json import MAX_JSON_DEPTH


class PackageInputTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)

    def test_existing_hash_encoding_is_unchanged(self):
        (self.path/'manifest.json').write_text(json.dumps(
            {'system': 'DIP', 'artifact_hash': 'ignored', 'metadata': {'label': '合成'}}, ensure_ascii=False))
        (self.path/'rules.jsonl').write_bytes(b'{"id":"synthetic"}\n')
        (self.path/'nested').mkdir()
        (self.path/'nested/payload.bin').write_bytes(bytes([0, 255, 10, 13]))
        # Captured with the previous hashing implementation before this change.
        self.assertEqual(artifact_hash(self.path),
                         'd8609ef8b14aa7a5b44930340729c017e9b8a2ca2378be81f065fda96809c8b4')

    def test_hashing_rejects_deep_manifest_before_canonicalization(self):
        nested = '['*(MAX_JSON_DEPTH+1)+'0'+']'*(MAX_JSON_DEPTH+1)
        (self.path/'manifest.json').write_text('{"extra":'+nested+'}')
        with patch('artifact_hash.canonical_json', side_effect=AssertionError('must not canonicalize')):
            with self.assertRaisesRegex(ValueError, 'JSON resource limit exceeded: depth: manifest.json'):
                artifact_hash(self.path)

    def test_file_total_and_count_limits_are_inclusive(self):
        (self.path/'a').write_bytes(b'123')
        (self.path/'b').write_bytes(b'45')
        for name, limit, message in [('MAX_FILE_BYTES', 3, 'file bytes'),
                                     ('MAX_PACKAGE_BYTES', 5, 'total bytes'),
                                     ('MAX_PACKAGE_FILES', 2, 'file count')]:
            with self.subTest(name=name):
                with patch('package_io.'+name, limit):
                    self.assertEqual(read_package_files(self.path), {'a': b'123', 'b': b'45'})
                with patch('package_io.'+name, limit-1):
                    with self.assertRaisesRegex(ValueError, message):
                        read_package_files(self.path)

    def test_empty_directories_count_toward_depth_and_entry_limits(self):
        (self.path/'one/two').mkdir(parents=True)
        for name, message in [('MAX_DIRECTORY_DEPTH', 'directory depth'),
                              ('MAX_PACKAGE_ENTRIES', 'directory entries')]:
            with self.subTest(name=name):
                with patch('package_io.'+name, 2):
                    self.assertEqual(read_package_files(self.path), {})
                with patch('package_io.'+name, 1):
                    with self.assertRaisesRegex(ValueError, message):
                        read_package_files(self.path)

    def test_default_file_limit_rejects_sparse_oversize_file(self):
        with (self.path/'oversize').open('wb') as stream:
            stream.truncate(MAX_FILE_BYTES + 1)
        with self.assertRaisesRegex(ValueError, 'file bytes'):
            read_package_files(self.path)

    def test_actual_read_size_is_checked_when_stat_underreports(self):
        (self.path/'growing').write_bytes(b'123')
        for name, message in [('MAX_FILE_BYTES', 'file bytes'), ('MAX_PACKAGE_BYTES', 'total bytes')]:
            with self.subTest(name=name), patch('package_io.'+name, 2), patch(
                    'package_io.os.fstat', return_value=SimpleNamespace(st_mode=stat.S_IFREG, st_size=0)):
                with self.assertRaisesRegex(ValueError, message):
                    read_package_files(self.path)

    def test_symlink_files_directories_and_root_are_rejected(self):
        with tempfile.TemporaryDirectory() as outside:
            external = Path(outside)
            (external/'data').write_bytes(b'external')
            for target in (external/'data', external, external/'missing'):
                link = self.path/'link'
                link.symlink_to(target)
                try:
                    with self.assertRaisesRegex(ValueError, 'symlinks are unsupported'):
                        read_package_files(self.path)
                finally:
                    link.unlink()
            (external/'root-link').symlink_to(self.path, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'symlinks are unsupported'):
                read_package_files(external/'root-link')

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'requires FIFO support')
    def test_special_file_is_rejected_before_open(self):
        os.mkfifo(self.path/'pipe')
        with patch('package_io.os.open', side_effect=AssertionError('must not open FIFO')):
            with self.assertRaisesRegex(ValueError, 'requires regular files'):
                read_package_files(self.path)


if __name__ == '__main__':
    unittest.main()
