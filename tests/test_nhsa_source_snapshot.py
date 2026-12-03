import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from prepare_nhsa_source_snapshot import MAX_BYTES, encode, prepare


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT'), 'requires explicit SDK checkout')
class SourceSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        self.enterContext(patch.object(sys, 'path', [str(self.sdk), *sys.path]))
        self.snapshot = {
            'schema_version': 'nhsa-dip-source-snapshot/v1',
            'provider_id': 'synthetic-source', 'tenant_id': 'test-tenant',
            'source_batch_id': 'test-batch',
            'dip_request_id': '99325e99-8593-41b9-bdda-54bad32939c2',
            'groups': [{'source_table': 'synthetic', 'rows': [{'id': 'enc-1'}]}],
            'dip_source': {
                'encounter_id': 'enc-1', 'source_revision': 'test-revision-1',
                'dictionary_systems': {'diagnosis': 'synthetic', 'procedure': 'synthetic'},
                'dictionary_versions': {'diagnosis': 'test', 'procedure': 'test'},
                'diagnoses_complete': True, 'procedures_complete': True,
                'diagnoses': [{'code': 'A09.0', 'coding_system': 'synthetic',
                               'coding_version': 'test', 'is_primary': True}],
                'procedures': [],
            },
        }

    def run_prepare(self, snapshot=None, **kwargs):
        raw = encode(self.snapshot if snapshot is None else snapshot)
        return prepare(raw, **({'expected_sha256': hashlib.sha256(raw).hexdigest(),
                               'tenant_id': 'test-tenant', 'provider_id': 'synthetic-source'} | kwargs))

    def test_replay_preserves_identity_and_binds_all_source_bytes(self):
        original = copy.deepcopy(self.snapshot)
        first, receipt = self.run_prepare()
        self.assertEqual(self.run_prepare(), (first, receipt))
        self.assertEqual(self.snapshot, original)
        self.assertEqual(first['dip_request_id'], self.snapshot['dip_request_id'])
        self.assertEqual(first['dip_source']['source_content_hash'], hashlib.sha256(encode(original)).hexdigest())
        self.assertEqual(receipt['request_sha256'], hashlib.sha256(encode(first)).hexdigest())
        self.assertFalse(receipt['provider_authenticated'])
        self.assertFalse(receipt['production_ready'])
        from unicare_sdk.data.semantics.dip_business_input import build_dip_case
        self.assertEqual(build_dip_case(**first['dip_source'])['principal_diagnosis'], 'A09.0')

    def test_tampered_source_or_wrong_expected_identity_is_rejected(self):
        digest = hashlib.sha256(encode(self.snapshot)).hexdigest()
        for key, value in [('tenant_id', 'other'), ('provider_id', 'other'),
                           ('dip_request_id', 'invalid'), ('source_batch_id', 'other'),
                           ('groups', [])]:
            with self.subTest(key=key):
                changed = self.snapshot | {key: value}
                with self.assertRaises(ValueError):
                    self.run_prepare(changed, expected_sha256=digest)
        for kw in ({'tenant_id': 'other'}, {'provider_id': 'other'}, {'expected_sha256': ''}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.run_prepare(**kw)

    def test_no_source_metadata_defaults_or_query_inference(self):
        for field in self.snapshot['dip_source']:
            changed = copy.deepcopy(self.snapshot)
            del changed['dip_source'][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.run_prepare(changed)
        for change in ({'procedures_complete': False}, {'diagnoses_complete': 'true'},
                       {'source_content_hash': 'a' * 64},
                       {'dictionary_versions': {'diagnosis': 'different', 'procedure': 'test'}}):
            changed = copy.deepcopy(self.snapshot)
            changed['dip_source'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_prepare(changed)

    def test_uuid_and_unknown_fields_cannot_be_silently_replaced(self):
        for value in ('', 'not-uuid', '00000000-0000-0000-0000-000000000000',
                      self.snapshot['dip_request_id'].upper()):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.run_prepare(self.snapshot | {'dip_request_id': value})
        with self.assertRaises(ValueError):
            self.run_prepare(self.snapshot | {'production_ready': True})
        changed = copy.deepcopy(self.snapshot)
        changed['dip_source']['diagnoses'][0]['encounter_id'] = 'other'
        with self.assertRaises(ValueError):
            self.run_prepare(changed)

    def test_ambiguous_json_and_oversized_source_are_rejected(self):
        for raw in (b'{"tenant_id":"a","tenant_id":"b"}', b'{"x":NaN}',
                    b'{"x":Infinity}', b' ' * (MAX_BYTES + 1)):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                prepare(raw, expected_sha256=hashlib.sha256(raw).hexdigest(),
                        tenant_id='test-tenant', provider_id='synthetic-source')

    def test_cli_private_artifacts_no_overwrite_and_no_source_logging(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.json'
            source.write_bytes(encode(self.snapshot))
            output = root / 'prepared'
            cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / 'scripts/prepare_nhsa_source_snapshot.py'),
                   '--sdk-root', str(self.sdk), '--snapshot', str(source),
                   '--expected-sha256', hashlib.sha256(source.read_bytes()).hexdigest(),
                   '--tenant', 'test-tenant', '--provider', 'synthetic-source', '--output', str(output)]
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(output.stat().st_mode & 0o777, 0o700)
            request = output / 'request.json'
            self.assertEqual(request.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(request.read_text()), self.run_prepare()[0])
            before = request.read_bytes()
            second = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(second.returncode, 1)
            self.assertEqual(before, request.read_bytes())
            self.assertNotIn('enc-1', result.stdout + result.stderr + second.stdout + second.stderr)


if __name__ == '__main__':
    unittest.main()
