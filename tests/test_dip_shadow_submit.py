import json
import hashlib
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from dip_signing_support import signed_worker_env


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT'), 'requires explicit SDK checkout')
class DIPSubmissionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        self.enterContext(patch.object(sys, 'path', [str(sdk), str(sdk.parents[1]),
            str(sdk.parents[1]/'services/platform/data_api'), *sys.path]))
        from unicare_sdk.data.semantics.dip_test_release import CONFIG_KEYS, verified_test_client
        from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
        from app.projections.dip_shadow_entry import DIPShadowHandler
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = {key: 'test' for key in CONFIG_KEYS}
        config.update(DIP_OPENCHS_URL='http://127.0.0.1:8888', DIP_OPENCHS_ARTIFACT_HASH='a'*64)
        self.env, _, _ = signed_worker_env(folder, config)
        self.js = SimpleNamespace(
            stream_info=AsyncMock(return_value=SimpleNamespace(config=SimpleNamespace(
                no_ack=False, storage='file', subjects=['test.dip.shadow.requested']))),
            publish=AsyncMock(return_value=SimpleNamespace(stream='test', seq=1)))
        self.producer = DIPShadowSubmitter(SimpleNamespace(jetstream=lambda: self.js), self.env)
        self.group = AsyncMock(return_value=SimpleNamespace(
            execution_mode='research', package_revision='test', artifact_hash='a'*64,
            status='insufficient_data', group=None, candidates=(), reason_codes=(), missing_paths=('age',)))
        self.client = verified_test_client(SimpleNamespace(group=self.group), self.env)
        self.sink = AsyncMock()
        self.handler = DIPShadowHandler(client=self.client,
            outbox=SimpleNamespace(tenant='test', sink=Mock(return_value=self.sink)), tenant='test',
            hash_salt='test-only-long-secret', require_release_binding=True)
        self.event = self.producer.prepare(request_id=str(uuid4()), encounter_id='PRIVATE',
            case={'principal_diagnosis': 'A09.0', 'procedures_complete': False})

    def message(self, event=None):
        return SimpleNamespace(subject=self.handler.subject, data=json.dumps(event or self.event).encode())

    def test_outbox_retry_preserves_content_types_and_integrity(self):
        from unicare_sdk.data.semantics.dip_submission_outbox import DIPSubmissionOutbox
        box = DIPSubmissionOutbox(self.producer)
        stored = dict(subject=self.producer.subject, envelope=deepcopy(self.event),
                      envelope_hash=hashlib.sha256(self.producer._encode(self.event)).hexdigest())
        retry = deepcopy(self.event)
        retry['timestamp'] = '2026-09-20T00:00:00+00:00'
        self.assertTrue(box._same_request(stored, retry))
        for field, value in [('principal_diagnosis', 'OTHER'), ('procedures_complete', 0)]:
            with self.subTest(field=field):
                changed = deepcopy(retry)
                changed['payload']['case'][field] = value
                self.assertFalse(box._same_request(stored, changed))
        changed = deepcopy(retry)
        changed['metadata']['retry_marker'] = 'different'
        self.assertFalse(box._same_request(stored, changed))
        self.assertFalse(box._same_request(dict(stored, subject='other'), retry))
        stored['envelope_hash'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'integrity mismatch'):
            box._same_request(stored, retry)

    async def test_real_producer_contract_preserves_missing_fields(self):
        self.assertEqual(self.event['schema_version'], 'v2')
        self.assertNotIn('age', self.event['payload']['case'])
        self.assertNotIn('procedures', self.event['payload']['case'])
        self.assertIs(self.event['payload']['case']['procedures_complete'], False)
        await self.handler.handle(self.message())
        self.group.assert_awaited_once_with(self.event['payload']['case'], tenant_id='test')
        self.sink.assert_awaited_once()
        self.assertNotIn('PRIVATE', json.dumps(self.sink.call_args.args[1]))

    def test_outbox_attempt_trace_changes_preserve_first_envelope_and_identity(self):
        from unicare_sdk.data.semantics.dip_submission_outbox import DIPSubmissionOutbox
        box = DIPSubmissionOutbox(self.producer)
        trace1 = {'traceparent': '00-'+'1'*32+'-'+'2'*16+'-01', 'tracestate': 'test=first'}
        trace2 = {'traceparent': '00-'+'3'*32+'-'+'4'*16+'-01', 'tracestate': 'test=retry'}
        for first_trace, next_trace in ((trace1, trace2), ({}, trace2), (trace1, {})):
            with self.subTest(first=first_trace, retry=next_trace):
                first = deepcopy(self.event)
                first['metadata'].update(first_trace)
                stored = dict(subject=self.producer.subject, envelope=first,
                    envelope_hash=hashlib.sha256(self.producer._encode(first)).hexdigest())
                retry = deepcopy(self.event)
                retry['metadata'].update(next_trace)
                retry['timestamp'] = '2026-09-20T01:00:00+00:00'
                stored_before, retry_before = deepcopy(stored), deepcopy(retry)
                self.assertTrue(box._same_request(stored, retry))
                self.assertEqual(stored, stored_before)
                self.assertEqual(retry, retry_before)
                # Trace changes never excuse a business/authorization/causal change.
                for key, value in (('data_classification', 'public'), ('retry_marker', True),
                                   ('baggage', 'authorization=changed')):
                    changed = deepcopy(retry)
                    changed['metadata'][key] = value
                    self.assertFalse(box._same_request(stored, changed))
                for key in ('correlation_id', 'causation_id'):
                    changed = deepcopy(retry)
                    changed[key] = str(uuid4())
                    self.assertFalse(box._same_request(stored, changed))
                changed = deepcopy(retry)
                changed['payload']['case']['procedures_complete'] = 0
                self.assertFalse(box._same_request(stored, changed))
                changed = deepcopy(retry)
                changed['payload']['case']['principal_diagnosis'] = 'changed'
                self.assertFalse(box._same_request(stored, changed))
                corrupt = deepcopy(stored)
                corrupt['envelope']['metadata']['traceparent'] = trace2['traceparent']
                with self.assertRaisesRegex(ValueError, 'integrity mismatch'):
                    box._same_request(corrupt, retry)

    async def test_every_binding_field_mismatch_blocks_before_group_and_commit(self):
        for key in self.event['payload']['release']:
            with self.subTest(key=key):
                event = json.loads(json.dumps(self.event))
                event['payload']['release'][key] = 'b'*64
                with self.assertRaises(ValueError):
                    await self.handler.handle(self.message(event))
        self.group.assert_not_awaited()
        self.sink.assert_not_awaited()

    async def test_unbound_v1_is_not_silently_assigned_current_release(self):
        self.event['schema_version'] = 'v1'
        del self.event['payload']['release']
        with self.assertRaisesRegex(ValueError, 'v2 release-bound'):
            await self.handler.handle(self.message())
        self.group.assert_not_awaited()
        self.sink.assert_not_awaited()

    async def test_producer_requires_matching_puback_and_no_core_fallback(self):
        receipt = await self.producer.publish(self.event)
        self.assertEqual(receipt['status'], 'queued')
        headers = self.js.publish.call_args.kwargs['headers']
        self.assertEqual(headers['Nats-Expected-Stream'], 'test')
        self.assertEqual(headers['Nats-Msg-Id'], self.event['event_id'])
        self.js.publish.return_value.stream = 'foreign'
        with self.assertRaises(ValueError):
            await self.producer.publish(self.event)
        self.js.publish.side_effect = TimeoutError('unconfirmed publish')
        with self.assertRaises(TimeoutError):
            await self.producer.publish(self.event)

    async def test_bad_stream_and_expired_release_prevent_publish(self):
        cfg = self.js.stream_info.return_value.config
        for key, value in [('storage', 'memory'), ('no_ack', True), ('subjects', ['test.>'])]:
            with self.subTest(key=key):
                old = getattr(cfg, key)
                setattr(cfg, key, value)
                with self.assertRaises(ValueError):
                    await self.producer.publish(self.event)
                setattr(cfg, key, old)
        with patch.object(self.producer.release, 'check_time', side_effect=ValueError('expired')):
            with self.assertRaises(ValueError):
                await self.producer.publish(self.event)
        self.js.publish.assert_not_awaited()

    async def test_publish_freezes_id_before_awaiting_stream_metadata(self):
        original_id = self.event['event_id']
        config = self.js.stream_info.return_value
        async def change_input(_):
            self.event['event_id'] = str(uuid4())
            return config
        self.js.stream_info.side_effect = change_input
        receipt = await self.producer.publish(self.event)
        self.assertEqual(receipt['event_id'], original_id)
        args, kwargs = self.js.publish.call_args
        self.assertEqual(json.loads(args[1])['event_id'], original_id)
        self.assertEqual(kwargs['headers']['Nats-Msg-Id'], original_id)

    async def test_tenant_size_invalid_uuid_and_nonfinite_inputs_fail_closed(self):
        for change in ({'tenant_id': 'foreign'}, {'event_id': 'invalid'},
                       {'payload': self.event['payload'] | {'case': {'value': float('nan')}}},
                       {'payload': self.event['payload'] | {'case': {'value': 'X'*1048576}}}):
            with self.subTest(field=next(iter(change))):
                with self.assertRaises(ValueError):
                    await self.producer.publish(self.event | change)
        self.js.publish.assert_not_awaited()
