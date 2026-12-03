"""Opt-in DIP shadow PostgreSQL + JetStream delivery test.

The test uses only disposable endpoints supplied by the external runner.
"""
import asyncio
import importlib.util
import os
import json
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4
import sys


ROOT = Path(__file__).resolve().parents[1]


def _migration_sql(name):
    statements = []
    path = ROOT.parent / 'unicare-stack/unicare-os/services/platform/data_api/migrations/versions' / name
    spec = importlib.util.spec_from_file_location(name.replace('.py', ''), path)
    module = importlib.util.module_from_spec(spec)
    with patch('alembic.op.execute', side_effect=statements.append):
        spec.loader.exec_module(module)
        module.upgrade()
    return statements


@unittest.skipUnless(os.getenv('DIP_SHADOW_PERSISTENCE_TEST') == '1',
                     'requires explicit disposable PostgreSQL and JetStream endpoints')
class DIPShadowPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_outbox_puback_audit_dedup_and_replay(self):
        import nats
        from types import SimpleNamespace
        self.enterContext(patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}))
        from sqlalchemy.engine import make_url
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        from openchs_http import OpenCHSService, make_handler
        from nats.js.api import StreamConfig
        sdk = Path(os.environ.get('UNICARE_SDK_ROOT',
                                 str(ROOT.parent.parent / 'unicare-os/shared/sdk'))).resolve()
        service_root = sdk.parents[1] / 'services/platform/data_api'
        with patch.object(sys, 'path', [str(service_root), str(sdk), str(sdk.parents[1]), *sys.path]):
            from app.projections.dip_shadow_outbox import (
                DIPShadowOutbox, DIPShadowRelay, DIPShadowJetStreamPublisher, bind_tenant,
            )
            from app.projections.dip_shadow_consumer import DIPShadowAuditConsumer
            from app.projections.dip_shadow_input import DIPShadowInputConsumer
            from app.projections.dip_shadow_entry import DIPShadowHandler
            from unicare_sdk.data.semantics.dip_grouper import OpenCHSDIPClient
            from unicare_sdk.infra.bus.contract_helpers import build_event_envelope

        database_url = os.environ['DRG_SHADOW_TEST_DATABASE_URL']
        nats_url = os.environ['DRG_SHADOW_TEST_NATS_URL']
        schema = f'dip_shadow_{uuid4().hex[:10]}'
        engine = create_async_engine(
            database_url, connect_args={'server_settings': {'search_path': schema}}
        )
        application_engine = None
        role = "dip_role_" + uuid4().hex
        role_created = False
        admin = await engine.connect()
        await admin.execute(text(f'CREATE SCHEMA "{schema}"'))
        await admin.commit()
        nc = consumer = server = thread = stream = subscription = input_stream = None
        package_holder = tempfile.TemporaryDirectory()
        try:
            spec = importlib.util.spec_from_file_location('dip_fixture', ROOT / 'tests/test_openchs_http.py')
            fixture = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fixture)
            package, manifest = fixture.OpenCHSHttpContractTests().make_package(package_holder.name)
            server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(OpenCHSService(package)))
            server.daemon_threads = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            client = OpenCHSDIPClient(
                base_url=f'http://127.0.0.1:{server.server_port}',
                package_revision=manifest['package_revision'], artifact_hash=manifest['artifact_hash'],
                dictionary_systems=manifest['code_dictionary_systems'],
                dictionary_versions=manifest['code_dictionary_versions'], mode='research')
            await admin.execute(text(f'SET search_path TO "{schema}"'))
            for statement in _migration_sql('032_dip_shadow_outbox.py') + _migration_sql('033_dip_shadow_audit.py'):
                sql = statement.replace('CREATE TABLE ', f'CREATE TABLE "{schema}".', 1)
                for command in (part.strip() for part in sql.split(';')):
                    if command:
                        await admin.execute(text(command))
            await admin.execute(text(f'CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS'))
            await admin.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO {role}'))
            await admin.execute(text(f'GRANT SELECT, INSERT, UPDATE ON dip_shadow_outbox TO {role}'))
            await admin.execute(text(f'GRANT SELECT, INSERT ON dip_shadow_audit TO {role}'))
            await admin.commit()
            role_created = True
            application_engine = create_async_engine(
                make_url(database_url).set(username=role, password=None), pool_size=1, max_overflow=0,
                connect_args={'server_settings': {'search_path': schema}})
            sessions = async_sessionmaker(application_engine, expire_on_commit=False)
            async with application_engine.connect() as connection:
                identity = (await connection.execute(text(
                    'SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user'))).one()
                self.assertEqual(tuple(identity), (role, False, False))
            nc = await nats.connect(nats_url)
            stream = f'DIPTEST_{uuid4().hex[:8]}'
            tenant = f'dip-test-{uuid4().hex[:8]}'
            subject = f'{tenant}.dip.shadow_diff'
            await nc.jetstream().add_stream(StreamConfig(name=stream, subjects=[subject], storage='file'))
            publisher = DIPShadowJetStreamPublisher(nc, stream, tenant)
            outbox = DIPShadowOutbox(sessions, tenant)
            event_id = str(uuid4())
            input_stream = 'DIPINPUT_' + uuid4().hex[:8]
            from dip_signing_support import signed_worker_env
            from unicare_sdk.data.semantics.dip_test_release import verified_test_client
            config = {
                'DIP_OPENCHS_URL': f'http://127.0.0.1:{server.server_port}',
                'DIP_OPENCHS_PACKAGE_REVISION': manifest['package_revision'],
                'DIP_OPENCHS_ARTIFACT_HASH': manifest['artifact_hash'],
                'DIP_SHADOW_OUTBOX_TENANT': tenant,
                'DIP_SHADOW_INPUT_STREAM': input_stream, 'DIP_SHADOW_OUTBOX_STREAM': stream,
            }
            for kind in ('diagnosis', 'procedure'):
                config[f'DIP_OPENCHS_{kind.upper()}_SYSTEM'] = manifest['code_dictionary_systems'][kind]
                config[f'DIP_OPENCHS_{kind.upper()}_VERSION'] = manifest['code_dictionary_versions'][kind]
            with tempfile.TemporaryDirectory() as signing_dir:
                env, _, private = signed_worker_env(Path(signing_dir), config)
                client = verified_test_client(client, env)
                del private
            handler = DIPShadowHandler(client=client, outbox=outbox, tenant=tenant,
                                       hash_salt='test-only-dip-secret-salt', require_release_binding=True)
            envelope = build_event_envelope(
                event_type='dip.shadow.requested', tenant_id=tenant,
                source_sid='SID::data::dip_test::input::v1', event_id=event_id, schema_version='v2',
                payload={'encounter_id': 'PRIVATE-ENCOUNTER',
                         'release': client.release_binding,
                         'case': {'principal_diagnosis': 'A09.0'}})
            await nc.jetstream().add_stream(StreamConfig(
                name=input_stream, subjects=[handler.subject], storage='file'))
            # Requests persist before a consumer starts; no Core NATS loss window.
            for seq in (1, 2):
                ack = await nc.jetstream().publish(handler.subject, json.dumps(envelope).encode())
                self.assertEqual(ack.seq, seq)
            attempts = []
            committed = asyncio.Event()
            async def fail_then_commit_without_ack(message):
                attempts.append(message.metadata.num_delivered)
                if len(attempts) == 1:
                    raise RuntimeError('injected pre-commit outage')
                result = await handler.handle(message)
                self.assertEqual(result.group, 'synthetic-group')
                committed.set()
                await asyncio.Event().wait()  # Simulated stop between DB commit and ACK.
            subscription = DIPShadowInputConsumer(
                nc, SimpleNamespace(subject=handler.subject, handle=fail_then_commit_without_ack),
                stream=input_stream, durable='dip-input-test',
                ack_wait=2, processing_timeout=1, retry_seconds=0.05)
            await subscription.start()
            await asyncio.wait_for(committed.wait(), timeout=10)
            await subscription.stop()
            self.assertGreaterEqual(attempts[-1], 2)
            info = await nc.jetstream().consumer_info(input_stream, 'dip-input-test')
            self.assertEqual(info.ack_floor.stream_seq, 0)
            subscription = DIPShadowInputConsumer(
                nc, handler, stream=input_stream, durable='dip-input-test',
                ack_wait=2, processing_timeout=1, retry_seconds=0.05)
            await subscription.start()
            for _ in range(150):
                info = await nc.jetstream().consumer_info(input_stream, 'dip-input-test')
                if info.ack_floor.stream_seq == 2:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(info.ack_floor.stream_seq, 2)
            await subscription.stop()
            async with sessions() as session, session.begin():
                await bind_tenant(session, tenant)
                rows = list((await session.execute(text('SELECT * FROM dip_shadow_outbox'))).mappings())
            self.assertEqual(len(rows), 1)
            stored_envelope = rows[0]['payload']
            self.assertEqual(stored_envelope['causation_id'], event_id)
            self.assertEqual(stored_envelope['payload']['artifact_hash'], manifest['artifact_hash'])
            self.assertNotIn('A09.0', json.dumps(stored_envelope))
            self.assertNotIn('PRIVATE-ENCOUNTER', json.dumps(stored_envelope))
            relay = DIPShadowRelay(sessions, publisher, batch_size=2, timeout=5, retry_seconds=1)
            consumer = DIPShadowAuditConsumer(sessions, nc, stream, tenant, 'dip-shadow-test')
            await consumer.start()
            self.assertEqual(await relay.relay_once(), 1)
            for _ in range(30):
                async with sessions() as session, session.begin():
                    await bind_tenant(session, tenant)
                    count = await session.scalar(text('SELECT count(*) FROM dip_shadow_audit'))
                if count == 1:
                    break
                await asyncio.sleep(0.1)
            self.assertEqual(count, 1)
            await consumer.stop()
            # Publish the exact envelope WITHOUT Nats-Msg-Id. JetStream accepts
            # a second message; durable database dedup, not transport dedup, wins.
            replay_ack = await nc.jetstream().publish(subject, json.dumps(stored_envelope).encode())
            self.assertEqual(replay_ack.seq, 2)
            consumer = DIPShadowAuditConsumer(sessions, nc, stream, tenant, 'dip-shadow-test')
            await consumer.start()
            for _ in range(100):
                info = await nc.jetstream().consumer_info(stream, 'dip-shadow-test')
                if info.ack_floor.stream_seq == 2:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(info.ack_floor.stream_seq, 2)
            await consumer.stop()
            async with sessions() as session, session.begin():
                await bind_tenant(session, tenant)
                audits = list((await session.execute(text('SELECT * FROM dip_shadow_audit'))).mappings())
                self.assertEqual(len(audits), 1)
                self.assertEqual(audits[0]['envelope'], stored_envelope)
                self.assertEqual(await session.scalar(text('SELECT status FROM dip_shadow_outbox')), 'delivered')
            from dip_shadow_rls_support import verify_dip_shadow_rls
            await verify_dip_shadow_rls(self, engine, sessions, tenant)
        finally:
            if subscription is not None:
                await subscription.stop()
            if consumer is not None:
                await consumer.stop()
            if nc is not None:
                if stream is not None:
                    await nc.jetstream().delete_stream(stream)
                if input_stream is not None:
                    await nc.jetstream().delete_stream(input_stream)
                await nc.close()
            if server is not None:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
            package_holder.cleanup()
            if application_engine is not None:
                await application_engine.dispose()
            await admin.rollback()
            await admin.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            if role_created:
                await admin.execute(text(f'DROP ROLE {role}'))
            await admin.commit()
            await admin.close()
            await engine.dispose()
