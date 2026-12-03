import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from dip_release_registry import sign_registry
from dip_signing_support import signed_worker_env


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT'), 'requires SDK checkout')
class DIPWorkerSigningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        self.enterContext(patch.object(sys, 'path', [str(sdk), str(sdk.parents[1]),
            str(sdk.parents[1] / 'services/platform/data_api'), *sys.path]))
        from unicare_sdk.data.semantics.dip_test_release import verified_test_client, CONFIG_KEYS
        self.verify = verified_test_client
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = {key: 'test' for key in CONFIG_KEYS}
        config.update(DIP_OPENCHS_URL='http://127.0.0.1:8888', DIP_OPENCHS_ARTIFACT_HASH='a' * 64)
        self.env, self.registry, self.private = signed_worker_env(self.directory, config)
        self.result = SimpleNamespace(execution_mode='research', package_revision='test', artifact_hash='a' * 64)
        self.client = SimpleNamespace(group=AsyncMock(return_value=self.result))

    def resign(self):
        Path(self.env['DIP_TEST_REGISTRY_PATH']).write_text(json.dumps(
            sign_registry(self.registry, self.private, key_id='test-key')))

    async def test_valid_signing_allows_grouping_and_binds_tenant(self):
        client = self.verify(self.client, self.env)
        self.assertIs(await client.group({}, tenant_id='test'), self.result)
        with self.assertRaises(ValueError):
            await client.group({}, tenant_id='foreign')
        self.client.group.assert_awaited_once()

    async def test_signed_wrong_scopes_fail(self):
        for field, value in [('environment', 'production'), ('system', 'DRG'),
                             ('execution_mode', 'production'), ('production_ready', True),
                             ('independent_golden_cases', True), ('registry_revision', 'old'),
                             ('expires_at', '2000-01-01T00:00:00Z'),
                             ('not_before', '2999-01-01T00:00:00Z')]:
            with self.subTest(field=field):
                old = self.registry[field]
                self.registry[field] = value
                self.resign()
                with self.assertRaises(ValueError):
                    self.verify(self.client, self.env)
                self.registry[field] = old
        self.resign()
        for field in ('DIP_OPENCHS_ARTIFACT_HASH', 'DIP_OPENCHS_DIAGNOSIS_VERSION',
                      'DIP_SHADOW_OUTBOX_TENANT', 'DIP_SHADOW_INPUT_STREAM',
                      'DIP_TEST_KEY_ID', 'DIP_TEST_PUBLIC_KEY_SHA256', 'DIP_TEST_REGISTRY_REVISION'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify(self.client, self.env | {field: 'wrong'})

    async def test_tamper_duplicate_oversize_and_missing_are_rejected(self):
        path = Path(self.env['DIP_TEST_REGISTRY_PATH'])
        original = path.read_text()
        for body in ('SECRET', 'x' * 65537, original.replace('test_active', 'active'),
                     '{"system":"DIP",' + original[1:], original.replace('false', 'NaN')):
            path.write_text(body)
            with self.assertRaises(ValueError) as error:
                self.verify(self.client, self.env)
            self.assertNotIn('SECRET', str(error.exception))
        path.unlink()
        with self.assertRaises(ValueError):
            self.verify(self.client, self.env)

    async def test_expiry_checked_after_group_before_result_returns(self):
        client = self.verify(self.client, self.env)
        with patch.object(client, 'check_time', side_effect=[None, ValueError('expired')]):
            with self.assertRaises(ValueError):
                await client.group({}, tenant_id='test')

    async def test_result_identity_checked(self):
        client = self.verify(self.client, self.env)
        self.result.artifact_hash = 'b' * 64
        with self.assertRaises(ValueError):
            await client.group({}, tenant_id='test')

    async def test_worker_blocks_before_network_and_accepts_signed_startup(self):
        from app.projections.dip_shadow_entry import run_dip_shadow_consumer
        # Replace only the NATS module at the connection boundary.
        connect = AsyncMock(side_effect=RuntimeError('network boundary reached'))
        env = dict(self.env, DIP_SHADOW_OUTBOX_ENABLED='true', DIP_SHADOW_HASH_SALT='test-only-long-salt')
        with patch.dict(sys.modules, {'nats': SimpleNamespace(connect=connect)}):
            with self.assertRaises(ValueError):
                await run_dip_shadow_consumer(env | {'DIP_TEST_KEY_ID': 'wrong'})
            connect.assert_not_awaited()
            with self.assertRaisesRegex(RuntimeError, 'network boundary reached'):
                await run_dip_shadow_consumer(env)
            connect.assert_awaited_once()
