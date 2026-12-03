import json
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
class DIPRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        self.enterContext(patch.object(sys, 'path', [str(sdk), str(sdk.parents[1]),
            str(sdk.parents[1]/'services/platform/data_api'), *sys.path]))
        from unicare_sdk.data.semantics.dip_test_release import CONFIG_KEYS, verified_test_client
        from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
        from unicare_sdk.data.semantics.dip_shadow_routing import input_route
        self.verify, self.route = verified_test_client, input_route
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clients, self.producers, self.envs = {}, {}, {}
        for version in ('A', 'B'):
            config = {key: 'test' for key in CONFIG_KEYS}
            config.update(DIP_OPENCHS_URL='http://127.0.0.1:8888', DIP_OPENCHS_PACKAGE_REVISION=version,
                          DIP_OPENCHS_ARTIFACT_HASH=version.lower()*64,
                          DIP_SHADOW_INPUT_ROUTING='release_v3')
            (folder/version).mkdir()
            env, _, _ = signed_worker_env(folder/version, config)
            self.envs[version] = env
            self.clients[version] = self.verify(SimpleNamespace(group=AsyncMock()), env)
            self.producers[version] = DIPShadowSubmitter(None, env)

    async def test_exact_subjects_and_durables_are_distinct_stable_and_tenant_scoped(self):
        a, b = [self.producers[v].route for v in ('A', 'B')]
        self.assertNotEqual(a.subject, b.subject)
        self.assertNotEqual(a.durable, b.durable)
        self.assertEqual(a, self.route(self.clients['A'], 'test'))
        self.assertTrue(a.subject.startswith('test.dip.shadow.requested.release.'))
        self.assertNotIn('*', a.subject)
        self.assertNotIn('>', a.subject)
        self.assertEqual(a.schema_version, 'v3')
        with self.assertRaises(ValueError):
            self.route(self.clients['A'], 'foreign')

    async def test_routing_cannot_be_changed_without_resigning(self):
        for mode in ('shared_v2', 'invalid', ''):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.verify(None, self.envs['A'] | {'DIP_SHADOW_INPUT_ROUTING': mode})
        stripped = dict(self.envs['A'])
        del stripped['DIP_SHADOW_INPUT_ROUTING']
        with self.assertRaises(ValueError):
            self.verify(None, stripped)

    async def test_spoofed_binding_on_another_route_never_groups_or_commits(self):
        from app.projections.dip_shadow_entry import DIPShadowHandler
        sink = AsyncMock()
        handler = DIPShadowHandler(client=self.clients['B'], tenant='test',
            outbox=SimpleNamespace(tenant='test', sink=Mock(return_value=sink)),
            hash_salt='test-only-routing-salt', require_release_binding=True)
        event = self.producers['A'].prepare(request_id=str(uuid4()), encounter_id='PRIVATE', case={})
        for subject in (self.producers['A'].subject, self.producers['B'].subject):
            with self.subTest(subject=subject), self.assertRaises(ValueError):
                await handler.handle(SimpleNamespace(subject=subject, data=json.dumps(event).encode()))
        self.clients['B']._client.group.assert_not_awaited()
        sink.assert_not_awaited()

    async def test_routed_producer_rejects_downgrade_and_wildcard_stream(self):
        producer = self.producers['A']
        event = producer.prepare(request_id=str(uuid4()), encounter_id='test', case={})
        js = SimpleNamespace(stream_info=AsyncMock(return_value=SimpleNamespace(config=SimpleNamespace(
            no_ack=False, storage='file', subjects=['test.dip.shadow.requested.>']))), publish=AsyncMock())
        producer.client = SimpleNamespace(jetstream=lambda: js)
        with self.assertRaises(ValueError):
            await producer.publish(event | {'schema_version': 'v2'})
        with self.assertRaises(ValueError):
            await producer.publish(event)
        js.publish.assert_not_awaited()

    async def test_consumer_rejects_broad_or_other_version_filter(self):
        from app.projections.dip_shadow_input import DIPShadowInputConsumer
        from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy
        a = self.producers['A'].route
        consumer = DIPShadowInputConsumer(None, SimpleNamespace(subject=a.subject),
                                          stream='test', durable=a.durable)
        config = ConsumerConfig(ack_policy=AckPolicy.EXPLICIT, deliver_policy=DeliverPolicy.ALL,
            filter_subject=a.subject, ack_wait=30, max_ack_pending=1, max_deliver=-1)
        consumer._validate(config)
        for subject in ('test.>', self.producers['B'].subject):
            config.filter_subject = subject
            with self.assertRaises(ValueError):
                consumer._validate(config)
