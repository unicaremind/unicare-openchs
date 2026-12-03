"""Cross-checkout DIP producer boundary tests; SDK path is explicit opt-in."""
import ast
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT'), 'requires explicit SDK checkout')
class DIPShadowEntryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        self.service = self.sdk.parents[1] / 'services/platform/data_api'
        self.paths = patch.object(sys, 'path', [str(self.service), str(self.sdk), str(self.sdk.parents[1]), *sys.path])
        self.paths.start()
        self.addCleanup(self.paths.stop)
        from app.projections.dip_shadow_entry import DIPShadowHandler, run_dip_shadow_consumer
        from unicare_sdk.data.semantics.dip_grouper import DIPGroupingResult
        self.run_entry = run_dip_shadow_consumer
        self.result = DIPGroupingResult('insufficient_data', None, (), ('MISSING',), ('age',),
                                        'research', 'test.1', 'a' * 64)
        self.client = SimpleNamespace(group=AsyncMock(return_value=self.result))
        self.sink = AsyncMock()
        self.outbox = SimpleNamespace(tenant='tenant-a', sink=Mock(return_value=self.sink))
        self.handler = DIPShadowHandler(client=self.client, outbox=self.outbox,
                                        tenant='tenant-a', hash_salt='test-only-long-secret')
        self.event = dict(event_id=str(uuid4()), event_type='dip.shadow.requested',
                          tenant_id='tenant-a', schema_version='v1',
                          timestamp='2026-09-19T00:00:00Z', source_sid='SID::data::test::input::v1',
                          metadata={}, payload={'encounter_id': 'PRIVATE',
                          'case': {'principal_diagnosis': 'A09.0', 'procedures_complete': False}})

    def message(self):
        return SimpleNamespace(subject=self.handler.subject, data=json.dumps(self.event).encode())

    async def test_incomplete_case_preserved_and_only_result_summary_enqueued(self):
        await self.handler.handle(self.message())
        self.client.group.assert_awaited_once_with(self.event['payload']['case'], tenant_id='tenant-a')
        payload = self.sink.call_args.args[1]
        self.assertEqual(payload['openchs']['status'], 'insufficient_data')
        self.assertIsNone(payload['openchs']['group'])
        self.assertEqual(payload['openchs']['missing_paths'], ['age'])
        self.assertNotIn('PRIVATE', json.dumps(payload))
        self.assertNotIn('A09.0', json.dumps(payload))

    async def test_invalid_envelopes_fail_before_grouping(self):
        for field, value in [('tenant_id', 'foreign'), ('event_id', 'bad'),
                             ('event_type', 'drg.shadow.requested'), ('schema_version', 'v2'),
                             ('payload', {'encounter_id': 'x', 'case': [], 'unknown': True})]:
            with self.subTest(field=field):
                message = self.message()
                message.data = json.dumps(self.event | {field: value}).encode()
                with self.assertRaises(ValueError):
                    await self.handler.handle(message)
        for message in [SimpleNamespace(subject='foreign.dip.shadow.requested', data=b'{}'),
                        SimpleNamespace(subject=self.handler.subject, data=b'X' * 1048577),
                        SimpleNamespace(subject=self.handler.subject, data=b'SECRET-INVALID')]:
            with self.assertRaises(ValueError) as caught:
                await self.handler.handle(message)
            self.assertNotIn('SECRET', str(caught.exception))
        self.client.group.assert_not_awaited()
        self.sink.assert_not_awaited()

    async def test_http_failure_does_not_create_success_audit(self):
        self.client.group.side_effect = RuntimeError('transport failure')
        with self.assertRaises(RuntimeError):
            await self.handler.handle(self.message())
        self.sink.assert_not_awaited()

    async def test_enqueue_failure_is_propagated(self):
        self.sink.side_effect = RuntimeError('database failure')
        with self.assertRaises(RuntimeError):
            await self.handler.handle(self.message())

    async def test_production_result_rejected(self):
        from dataclasses import replace
        self.client.group.return_value = replace(self.result, execution_mode='production')
        with self.assertRaises(ValueError):
            await self.handler.handle(self.message())
        self.sink.assert_not_awaited()

    async def test_disabled_worker_needs_no_infrastructure(self):
        await self.run_entry({})
        with self.assertRaises(ValueError):
            await self.run_entry({'DIP_SHADOW_OUTBOX_ENABLED': 'invalid'})
        with self.assertRaises(ValueError):
            await self.run_entry({'DIP_SHADOW_OUTBOX_ENABLED': 'true'})

    async def test_worker_dispatch_routes_to_dip_entry(self):
        # Execute the actual dispatch function without unrelated worker imports.
        tree = ast.parse((self.service / 'worker.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'run_worker')
        namespace = {'os': os}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'worker.py', 'exec'), namespace)
        with patch('app.projections.dip_shadow_entry.run_dip_shadow_consumer', new_callable=AsyncMock) as run:
            await namespace['run_worker']('dip_shadow')
            run.assert_awaited_once_with(os.environ)
