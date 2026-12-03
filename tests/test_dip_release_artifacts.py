import base64
import json
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from build_dip_golden_packet import build_packet, write_packet
from dip_release_registry import production_gate, sign_registry, verify_registry

ROOT = Path(__file__).resolve().parents[1]


class DIPReleaseArtifactTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / 'docs/gold_std/9e2c114b0bc0c0103b4a.xlsx').exists(), 'requires local gold_std workbook')
    def test_packet_is_pending_and_never_invents_expected_group(self):
        packet = build_packet([ROOT / 'docs/gold_std/9e2c114b0bc0c0103b4a.xlsx'])
        self.assertEqual(packet['system'], 'DIP')
        self.assertFalse(packet['production_ready'])
        self.assertEqual(packet['independent_golden_cases'], 0)
        self.assertGreater(packet['candidate_cases'], 0)
        self.assertTrue(all(row['expected'] is None for row in packet['records']))
        self.assertTrue(all(row['review_status'] == 'pending_independent_review' for row in packet['records']))

    @unittest.skipUnless((ROOT / 'docs/gold_std/9e2c114b0bc0c0103b4a.xlsx').exists(), 'requires local gold_std workbook')
    def test_packet_disk_hash_binds_exact_jsonl(self):
        with tempfile.TemporaryDirectory() as directory:
            packet = write_packet(Path(directory), [ROOT / 'docs/gold_std/9e2c114b0bc0c0103b4a.xlsx'])
            raw = (Path(directory) / 'golden-cases.jsonl').read_bytes()
            import hashlib
            self.assertEqual(packet['cases_sha256'], hashlib.sha256(raw).hexdigest())
            self.assertEqual(json.loads((Path(directory) / 'packet.json').read_text())['cases_sha256'], packet['cases_sha256'])

    def test_ed25519_signature_and_gate(self):
        private = Ed25519PrivateKey.generate()
        public = private.public_key()
        registry = {
            'registry_revision': 'dip-test-2026-09-19',
            'status': 'candidate',
            'production_ready': False,
            'independent_golden_cases': 0,
            'semantic_approval': {'status': 'pending'},
            'deployment_authorization': {'status': 'pending'},
        }
        signed = sign_registry(registry, private, key_id='test-key')
        self.assertTrue(verify_registry(signed, public))
        self.assertFalse(verify_registry(dict(signed, registry_revision='tampered'), public))
        self.assertIn('registry is not active', production_gate(signed, signature_valid=True))
        self.assertIn('registry signature is not trusted', production_gate(signed, signature_valid=False))

    def test_signed_test_release_is_scoped_and_bound(self):
        from dip_release_registry import test_release_gate
        private = Ed25519PrivateKey.generate()
        registry = {
            'registry_revision': 'dip-test-2026-09-19',
            'environment': 'test', 'system': 'DIP', 'status': 'test_active',
            'production_ready': False, 'execution_mode': 'research',
            'package_revision': 'test.1', 'artifact_hash': 'a' * 64,
            'independent_golden_cases': 0,
            'semantic_approval': {'status': 'test_approved'},
            'deployment_authorization': {'status': 'test_authorized'},
        }
        signed = sign_registry(registry, private, key_id='ephemeral-test-key')
        args = dict(trusted_keys={'ephemeral-test-key': private.public_key()},
                    artifact_hash='a' * 64, package_revision='test.1')
        self.assertEqual(test_release_gate(signed, **args), [])
        for tampered in [dict(signed, artifact_hash='b' * 64),
                         dict(signed, environment='production')]:
            self.assertTrue(test_release_gate(tampered, **args))
        self.assertTrue(test_release_gate(signed, **(args | {'trusted_keys': {}})))
        self.assertTrue(test_release_gate(signed, **(args | {
            'trusted_keys': {'ephemeral-test-key': Ed25519PrivateKey.generate().public_key()}})))
        self.assertTrue(test_release_gate(signed, **(args | {'artifact_hash': 'b' * 64})))
        self.assertIn('test registry cannot authorize production',
                      production_gate(signed, signature_valid=True))
        signed['semantic_approval']['status'] = 'tampered'
        self.assertEqual(registry['semantic_approval']['status'], 'test_approved')
        self.assertFalse(verify_registry(signed, private.public_key()))


if __name__ == '__main__':
    unittest.main()
