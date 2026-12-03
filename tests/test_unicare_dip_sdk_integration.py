"""Opt-in socket test for the standalone DIP SDK client."""
import json
import importlib.util
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from openchs_http import OpenCHSService, make_handler

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT') and os.getenv('OPENCHS_LOOPBACK_TEST') == '1',
                     'requires explicit SDK checkout and loopback test opt-in')
class StandaloneDIPSDKTests(unittest.IsolatedAsyncioTestCase):
    async def test_dip_socket_client(self):
        sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        with patch.object(sys, 'path', [str(sdk), str(sdk.parents[1]), *sys.path]):
            from unicare_sdk.data.semantics.dip_grouper import OpenCHSDIPClient
        spec = importlib.util.spec_from_file_location('dip_http_fixture', ROOT / 'tests/test_openchs_http.py')
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with tempfile.TemporaryDirectory() as directory:
            package, manifest = fixture.OpenCHSHttpContractTests().make_package(directory)
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives import serialization
            from dip_release_registry import sign_registry, test_release_gate, production_gate
            private = Ed25519PrivateKey.generate()
            public = private.public_key()
            signed = sign_registry({
                'registry_revision': 'dip-test-rehearsal-2026-09-19',
                'environment': 'test', 'system': 'DIP', 'status': 'test_active',
                'production_ready': False, 'execution_mode': 'research',
                'independent_golden_cases': 0,
                'package_revision': manifest['package_revision'],
                'artifact_hash': manifest['artifact_hash'],
                'semantic_approval': {'status': 'test_approved'},
                'deployment_authorization': {'status': 'test_authorized'},
            }, private, key_id='ephemeral-test-key')
            # Verify a serialized signature against the separately configured key.
            signed = json.loads(json.dumps(signed))
            self.assertEqual(test_release_gate(
                signed, trusted_keys={'ephemeral-test-key': public},
                artifact_hash=manifest['artifact_hash'],
                package_revision=manifest['package_revision']), [])
            del private  # Never persist or print private key material.
            server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(OpenCHSService(package)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                client = OpenCHSDIPClient(
                    base_url=f'http://127.0.0.1:{server.server_port}',
                    package_revision=manifest['package_revision'],
                    artifact_hash=manifest['artifact_hash'],
                    dictionary_systems=manifest['code_dictionary_systems'],
                    dictionary_versions=manifest['code_dictionary_versions'],
                    mode='research',
                )
                result = await client.group({
                    'principal_diagnosis': 'A09.0',
                }, tenant_id='dip-test-tenant')
                self.assertEqual(result.status, 'grouped')
                self.assertEqual(result.group, 'synthetic-group')
                self.assertEqual(result.execution_mode, 'research')
                self.assertEqual(result.package_revision, manifest['package_revision'])
                self.assertEqual(result.artifact_hash, manifest['artifact_hash'])
                production = OpenCHSDIPClient(
                    base_url=f'http://127.0.0.1:{server.server_port}',
                    package_revision=manifest['package_revision'],
                    artifact_hash=manifest['artifact_hash'],
                    dictionary_systems=manifest['code_dictionary_systems'],
                    dictionary_versions=manifest['code_dictionary_versions'],
                    mode='production',
                    context={'region': 'test', 'care_setting': 'inpatient',
                             'reference_date': '2026-09-19'},
                )
                from unicare_sdk.data.semantics.dip_grouper import DIPGroupingError
                with self.assertRaisesRegex(DIPGroupingError, 'HTTP 409'):
                    await production.group({'principal_diagnosis': 'A09.0'},
                                           tenant_id='dip-test-tenant')
                if os.getenv('DIP_SIGNING_TEST_OUTPUT'):
                    output = Path(os.environ['DIP_SIGNING_TEST_OUTPUT'])
                    output.mkdir(parents=True, exist_ok=False)
                    (output / 'registry.json').write_text(json.dumps(signed, indent=2) + '\n')
                    (output / 'test-public-key.pem').write_bytes(public.public_bytes(
                        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
                    (output / 'report.json').write_text(json.dumps({
                        'environment': 'test', 'signature_verified': True,
                        'test_gate_passed': True, 'http_status': result.status,
                        'group': result.group, 'execution_mode': result.execution_mode,
                        'production_http_status': 409,
                        'production_blockers': production_gate(signed, signature_valid=True),
                        'independent_golden_cases': 0,
                    }, indent=2) + '\n')
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
