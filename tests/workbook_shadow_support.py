"""Disposable PostgreSQL/JetStream persistence check for workbook HTTP tests."""
import asyncio
import importlib.util
import json
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4
import sys


async def verify_shadow_persistence(test, backend, inp, result, sdk, database_url, nats_url):
    import nats
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    service_root = sdk.parents[1] / 'services/platform/data_api'
    with patch.object(sys, 'path', [str(service_root), str(sdk), str(sdk.parents[1]), *sys.path]):
        from app.projections.drg_shadow_outbox import ShadowOutbox, ShadowRelay, ShadowJetStreamPublisher
        from app.projections.drg_shadow_consumer import ShadowAuditConsumer
        from unicare_sdk.data.semantics.knowledge_graph.drg_graph.shadow.backend import ShadowDRGBackend
    schema = 'openchs_http_test_' + uuid4().hex
    stream = 'OPENCHS_HTTP_' + uuid4().hex
    role = 'openchs_test_role_' + uuid4().hex
    tenant = 'synthetic-tenant'
    subject = tenant + '.drg.shadow_diff'
    admin = create_async_engine(database_url)
    engine = None
    application = None
    nc = None
    consumer = None
    created_schema = created_stream = False
    created_role = False
    try:
        async with admin.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA {schema}'))
        created_schema = True
        engine = create_async_engine(database_url, connect_args={'server_settings': {'search_path': schema}})
        statements = []
        for name in ('030_drg_shadow_outbox.py', '031_drg_shadow_audit.py'):
            spec = importlib.util.spec_from_file_location('openchs_test_migration', service_root/'migrations/versions'/name)
            migration = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(migration)
            with patch.object(migration.op, 'execute', statements.append):
                migration.upgrade()
        async with engine.begin() as connection:
            for batch in statements:
                for statement in batch.split(';'):
                    if statement.strip():
                        await connection.execute(text(statement))
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS'))
            await connection.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO {role}'))
            await connection.execute(text(f'GRANT SELECT,INSERT,UPDATE ON drg_shadow_outbox TO {role}'))
            await connection.execute(text(f'GRANT SELECT,INSERT ON drg_shadow_audit TO {role}'))
        created_role = True
        # A genuinely separate login, not an administrator connection with a WHERE filter.
        application = create_async_engine(make_url(database_url).set(username=role, password=None),
                                         connect_args={'server_settings': {'search_path': schema}})
        sessions = async_sessionmaker(application, expire_on_commit=False)
        async with application.connect() as connection:
            identity = (await connection.execute(text(
                'SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user'))).one()
            test.assertEqual(tuple(identity), (role, False, False))
        nc = await nats.connect(nats_url)
        from workbook_recompute_support import verify_recompute_entry
        await verify_recompute_entry(test, sdk, schema, database_url, nc)
        js = nc.jetstream()
        await js.add_stream(name=stream, subjects=[subject], storage='file', no_ack=False)
        created_stream = True
        sink = ShadowOutbox(sessions, tenant).sink(tenant, str(uuid4()))
        async def diff_sink(diff):
            await sink('drg.shadow_diff', diff)
        # Deliberate synthetic baseline; this is not a live OpenDRG comparison.
        baseline = replace(result, drg_code='TEST-BASELINE', backend='synthetic-reference')
        class Baseline:
            async def group(self, *_args, **_kwargs):
                return baseline
        shadow = ShadowDRGBackend(Baseline(), backend, salt='test-only-salt', diff_sink=diff_sink)
        inp = replace(inp, extra={'encounter_id': 'test-only-encounter'})
        for _ in range(2):
            test.assertIs(await shadow.group(inp), baseline)
        async with engine.connect() as connection:
            rows = list((await connection.execute(text('SELECT * FROM drg_shadow_outbox'))).mappings())
        test.assertEqual(len(rows), 1)
        envelope = rows[0]['payload']
        payload = envelope['payload']
        test.assertEqual(payload['shadow']['group'], result.drg_code)
        test.assertEqual(payload['shadow']['mdc'], result.mdc_code)
        test.assertEqual(payload['shadow']['adrg'], result.adrg_code)
        test.assertIn('group', payload['changed_fields'])
        test.assertNotIn('test-only-encounter', json.dumps(payload))
        test.assertNotIn('J18.900', json.dumps(payload))
        consumer = ShadowAuditConsumer(sessions, nc, stream, tenant, 'openchs-test-audit')
        await consumer.start()
        relay = ShadowRelay(sessions, ShadowJetStreamPublisher(nc, stream, tenant))
        test.assertEqual(await relay.relay_once(), 1)
        async def wait_ack(sequence):
            async with asyncio.timeout(10):
                while (await js.consumer_info(stream, 'openchs-test-audit')).ack_floor.stream_seq < sequence:
                    await asyncio.sleep(0.05)
        await wait_ack(1)
        # Bypass JetStream's message-ID deduplication; database consumer must dedup.
        await consumer.stop()
        await js.publish(subject, json.dumps(envelope).encode())
        consumer = ShadowAuditConsumer(sessions, nc, stream, tenant, 'openchs-test-audit')
        await consumer.start()
        await wait_ack(2)
        async with engine.connect() as connection:
            audits = list((await connection.execute(text('SELECT * FROM drg_shadow_audit'))).mappings())
            status = await connection.scalar(text('SELECT status FROM drg_shadow_outbox'))
        test.assertEqual(len(audits), 1)
        test.assertEqual(audits[0]['envelope'], envelope)
        test.assertEqual(status, 'delivered')
        await consumer.stop()
        consumer = None
        from workbook_shadow_rls_support import verify_shadow_rls
        await verify_shadow_rls(test, engine, sessions, tenant)
    finally:
        try:
            if consumer:
                await consumer.stop()
            if nc and created_stream:
                await nc.jetstream().delete_stream(stream)
        finally:
            if nc:
                await nc.close()
            if application:
                await application.dispose()
            if engine:
                await engine.dispose()
            try:
                if created_schema:
                    async with admin.begin() as connection:
                        await connection.execute(text(f'DROP SCHEMA {schema} CASCADE'))
                if created_role:
                    async with admin.begin() as connection:
                        await connection.execute(text(f'DROP ROLE {role}'))
            finally:
                await admin.dispose()
