import copy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dip_release_registry import sign_registry
from nhsa_test_source import (KEY_ID, PROVIDER, authenticate, deliver, digest,
                              install_test_gate, issue, manifest_header, verify_delivery)
from prepare_nhsa_source_snapshot import encode, prepare
import test_nhsa_source_snapshot


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT'), 'requires explicit SDK checkout')
class SignedSourceTests(unittest.TestCase):
    def setUp(self):
        test_nhsa_source_snapshot.SourceSnapshotTests.setUp(self)
        self.snapshot['provider_id'] = PROVIDER
        self.key = Ed25519PrivateKey.generate()
        self.raw, self.manifest = issue(self.snapshot, self.key)
        self.kw = dict(public_key=self.key.public_key(), tenant='test-tenant', environment='test')

    def test_signed_inventory_and_fixed_identity_are_verified(self):
        body, receipt = verify_delivery(self.raw, self.manifest, **self.kw)
        self.assertTrue(receipt['provider_authenticated'])
        self.assertTrue(receipt['source_completeness_verified_against_test_inventory'])
        self.assertFalse(receipt['production_ready'])
        self.assertEqual(verify_delivery(self.raw, self.manifest, **self.kw), (body, receipt))
        self.assertEqual(self.manifest['inventory']['procedures']['count'], 0)

    def test_wrong_key_scope_and_expiry_rejected(self):
        for kw in ({'public_key': Ed25519PrivateKey.generate().public_key()},
                   {'tenant': 'other'}, {'environment': 'production'}):
            with self.subTest(kw=list(kw)), self.assertRaises(ValueError):
                verify_delivery(self.raw, self.manifest, **(self.kw | kw))
        raw, manifest = issue(self.snapshot, self.key, now=datetime.now(timezone.utc)-timedelta(hours=1))
        with self.assertRaises(ValueError):
            verify_delivery(raw, manifest, **self.kw)
        changed = copy.deepcopy(self.manifest)
        changed['tenant_id'] = 'other'
        with self.assertRaises(ValueError):
            verify_delivery(self.raw, changed, **self.kw)

    def test_resigned_export_cannot_bypass_inventory_checks(self):
        for mutate in (
            lambda m: m['inventory']['diagnoses'].update(count=2),
            lambda m: m['inventory']['procedures'].update(sha256='a'*64),
            lambda m: m.update(export_closed=False),
            lambda m: m.update(source_revision='other'),
        ):
            changed = copy.deepcopy(self.manifest)
            mutate(changed)
            changed = sign_registry(changed, self.key, key_id=KEY_ID)
            with self.assertRaises(ValueError):
                verify_delivery(self.raw, changed, **self.kw)

    def test_truncated_export_cannot_reuse_original_inventory(self):
        snapshot = copy.deepcopy(self.snapshot)
        snapshot['dip_source']['diagnoses'].append({
            'code': 'SECONDARY-TEST', 'coding_system': 'synthetic',
            'coding_version': 'test', 'is_primary': False})
        _, manifest = issue(snapshot, self.key)
        snapshot['dip_source']['diagnoses'].pop()
        raw = encode(snapshot)
        import hashlib
        body, _ = prepare(raw, expected_sha256=hashlib.sha256(raw).hexdigest(),
                          tenant_id='test-tenant', provider_id=PROVIDER)
        # Even a freshly signed transport hash cannot replace the original
        # inventory proof with a truncated list.
        manifest.update(snapshot_sha256=hashlib.sha256(raw).hexdigest(), request_sha256=digest(body))
        manifest = sign_registry(manifest, self.key, key_id=KEY_ID)
        with self.assertRaises(ValueError):
            verify_delivery(raw, manifest, **self.kw)

    def test_test_gate_blocks_before_route_and_accepts_signed_producer(self):
        import asyncio
        import httpx
        from fastapi import FastAPI, Request

        async def run():
            app = FastAPI()
            calls = []
            install_test_gate(app, **self.kw)

            @app.post('/api/v1/data/nhsa/materialize')
            async def route(request: Request):
                calls.append(await request.json())
                return {'command_id': 'test-command'}

            body, _ = verify_delivery(self.raw, self.manifest, **self.kw)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as http:
                endpoint = '/api/v1/data/nhsa/materialize'
                for headers, value in (
                    ({'x-tenant-id': 'test-tenant'}, body),
                    ({'x-tenant-id': 'other', 'x-nhsa-test-source': manifest_header(self.manifest)}, body),
                    ({'x-tenant-id': 'test-tenant', 'x-nhsa-test-source': manifest_header(self.manifest)}, {}),
                ):
                    response = await http.post(endpoint, json=value, headers=headers)
                    self.assertEqual(response.status_code, 401)
                self.assertEqual(calls, [])
                with tempfile.TemporaryDirectory() as folder:
                    path = Path(folder)
                    (path/'baseline-source-snapshot.json').write_bytes(self.raw)
                    (path/'baseline-source-manifest.json').write_bytes(encode(self.manifest))
                    sent, receipt, command = await deliver(path, 'baseline', http=http, endpoint=endpoint, **self.kw)
                self.assertEqual(calls, [body])
                self.assertEqual(sent, body)
                self.assertEqual(receipt['command_id'], command['command_id'])
        asyncio.run(run())


if __name__ == '__main__':
    unittest.main()
