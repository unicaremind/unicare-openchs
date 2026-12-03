"""Exercise the DIP source transaction outbox against an owned test deployment.

Creates the actual DIP input outbox migration and a synthetic business table in
the disposable PostgreSQL database. Uses its non-superuser role for all tested
transactions/relay. This does not connect a real business system.
"""
import argparse
import asyncio
import json
from pathlib import Path
import re
import sys
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from check_dip_worker_rehearsal import owned_containers
from run_dip_worker_rehearsal import load_module, save


async def exercise(args, state):
    import asyncpg
    import nats
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
    from unicare_sdk.data.semantics.dip_submission_outbox import DIPSubmissionOutbox

    envs = {v: json.loads((args.output/v/'worker-env.json').read_text()) for v in ('A', 'B')}
    role, tenant = state['role'], state['tenant']
    if not re.fullmatch(r'dip_app_[0-9a-f]{12}', role):
        raise ValueError('Unexpected test application role')
    nc = await nats.connect(envs['A']['NATS_URL'])
    engine = create_async_engine(envs['A']['DIP_SHADOW_OUTBOX_DATABASE_URL'], pool_size=2, max_overflow=0)
    admin = await asyncpg.connect(host='127.0.0.1', port=state['pg_port'], user='postgres', database='postgres')
    try:
        if not await admin.fetchval("SELECT to_regclass('public.dip_submission_outbox')"):
            migration = load_module('dip_input_migration', args.unicare /
                'services/platform/data_api/migrations/versions/035_dip_submission_outbox.py')
            statements = []
            with patch.object(migration.op, 'execute', statements.append):
                migration.upgrade()
            for statement in statements:
                await admin.execute(statement)
        if not await admin.fetchval("SELECT to_regclass('public.dip_test_source_business')"):
            await admin.execute('''
                CREATE TABLE dip_test_source_business (tenant_id TEXT NOT NULL, id UUID NOT NULL,
                    note TEXT NOT NULL, PRIMARY KEY(tenant_id,id));
                ALTER TABLE dip_test_source_business ENABLE ROW LEVEL SECURITY;
                ALTER TABLE dip_test_source_business FORCE ROW LEVEL SECURITY;
                CREATE POLICY dip_test_business_tenant ON dip_test_source_business
                    USING(tenant_id=current_setting('app.current_tenant_id',true))
                    WITH CHECK(tenant_id=current_setting('app.current_tenant_id',true));
            ''')
        await admin.execute(f'GRANT SELECT,INSERT,UPDATE ON dip_submission_outbox,dip_test_source_business TO {role}')
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        producers = {v: DIPShadowSubmitter(nc, env) for v, env in envs.items()}
        boxes = {v: DIPSubmissionOutbox(producer) for v, producer in producers.items()}

        async def bind(session):
            await session.execute(text("SELECT set_config('app.current_tenant_id', :t, true)"), {'t': tenant})

        async def source_row(event_id):
            async with sessions() as session:
                async with session.begin():
                    await bind(session)
                    return (await session.execute(text('''SELECT status,attempts,last_error,puback_stream,puback_seq
                        FROM dip_submission_outbox WHERE tenant_id=:t AND event_id=CAST(:id AS UUID)'''),
                        {'t': tenant, 'id': event_id})).mappings().one_or_none()

        def prepare():
            return producers['A'].prepare(request_id=str(uuid4()), encounter_id='SYNTHETIC-SOURCE-TXN',
                                          case={'principal_diagnosis': 'A09.0'})

        async def business(session, event, note='initial'):
            await session.execute(text('INSERT INTO dip_test_source_business VALUES (:t,CAST(:id AS UUID),:n)'),
                                  {'t': tenant, 'id': event['event_id'], 'n': note})

        async with sessions() as session:
            identity = (await session.execute(text('SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user'))).one()
            assert tuple(identity) == (False, False)
            assert await session.scalar(text('SELECT count(*) FROM dip_submission_outbox')) == 0
        before = (await nc.jetstream().stream_info(producers['A'].stream)).state.messages
        rolled_back = prepare()
        class Rollback(Exception):
            pass
        try:
            async with sessions() as session:
                async with session.begin():
                    await bind(session)
                    await business(session, rolled_back)
                    await boxes['A'].enqueue(session, rolled_back)
                    raise Rollback()
        except Rollback:
            pass
        assert await source_row(rolled_back['event_id']) is None
        assert await admin.fetchval('SELECT count(*) FROM dip_test_source_business WHERE id=$1',
                                   uuid_from(rolled_back['event_id'])) == 0
        assert (await nc.jetstream().stream_info(producers['A'].stream)).state.messages == before

        event = prepare()
        async with sessions() as session:
            with_error = False
            try:
                await boxes['A'].enqueue(session, event)
            except ValueError:
                with_error = True
            assert with_error and not session.in_transaction()
            async with session.begin():
                with_error = False
                try:
                    await boxes['A'].enqueue(session, event)
                except ValueError:
                    with_error = True
                assert with_error  # Missing tenant context never creates a row.
        async with sessions() as session:
            async with session.begin():
                await bind(session)
                await business(session, event)
                assert (await boxes['A'].enqueue(session, event))['status'] == 'staged'
        assert (await source_row(event['event_id']))['status'] == 'pending'
        # Even direct SQL through the application role cannot forge a foreign row
        # or mark delivery without a complete durable receipt.
        for statement, expected in ((
            "INSERT INTO dip_submission_outbox (tenant_id,event_id,subject,envelope_hash,envelope) "
            "VALUES ('foreign-test-tenant',CAST(:id AS UUID),'test','hash','{}')", '42501'), (
            "UPDATE dip_submission_outbox SET status='delivered',puback_stream='test',"
            "delivered_at=CURRENT_TIMESTAMP,puback_seq=NULL WHERE event_id=CAST(:id AS UUID)", '23514')):
            try:
                async with sessions() as session:
                    async with session.begin():
                        await bind(session)
                        await session.execute(text(statement), {'id': event['event_id']})
            except DBAPIError as error:
                assert error.orig.sqlstate == expected
            else:
                raise AssertionError('Database isolation/receipt constraint did not reject invalid write')
        assert (await nc.jetstream().stream_info(producers['A'].stream)).state.messages == before
        assert await boxes['B'].relay_once(sessions) is False
        assert (await source_row(event['event_id']))['attempts'] == 0

        # Same prepared envelope is idempotent; a conflicting UUID rolls back its business update.
        async with sessions() as session:
            async with session.begin():
                await bind(session)
                await boxes['A'].enqueue(session, event)
        conflicting = json.loads(json.dumps(event))
        conflicting['payload']['case']['principal_diagnosis'] = 'OTHER'
        try:
            async with sessions() as session:
                async with session.begin():
                    await bind(session)
                    await session.execute(text('UPDATE dip_test_source_business SET note=\'changed\' WHERE id=CAST(:id AS UUID)'),
                                          {'id': event['event_id']})
                    await boxes['A'].enqueue(session, conflicting)
        except ValueError:
            pass
        else:
            raise AssertionError('Conflicting request ID was accepted')
        assert await admin.fetchval('SELECT note FROM dip_test_source_business WHERE id=$1', uuid_from(event['event_id'])) == 'initial'

        with patch.object(producers['A'], 'publish', AsyncMock(side_effect=ConnectionError('PRIVATE-ERROR'))):
            assert await boxes['A'].relay_once(sessions) is False
        row = await source_row(event['event_id'])
        assert row['status'] == 'pending' and row['last_error'] == 'ConnectionError'
        await asyncio.sleep(1.1)
        publish = producers['A'].publish
        async def ack_lost(envelope):
            await publish(envelope)
            raise TimeoutError('simulated PubAck loss')
        with patch.object(producers['A'], 'publish', ack_lost):
            assert await boxes['A'].relay_once(sessions) is False
        assert (await source_row(event['event_id']))['status'] == 'pending'
        await asyncio.sleep(1.1)
        results = await asyncio.gather(boxes['A'].relay_once(sessions), boxes['A'].relay_once(sessions))
        assert sorted(results) == [False, True]
        row = await source_row(event['event_id'])
        assert row['status'] == 'delivered' and row['attempts'] == 3
        assert row['puback_stream'] == producers['A'].stream and row['puback_seq'] > 0

        for _ in range(150):
            async with sessions() as session:
                async with session.begin():
                    await bind(session)
                    audited = (await session.execute(text('SELECT envelope FROM dip_shadow_audit '
                        "WHERE envelope->>'causation_id'=:id"), {'id': event['event_id']})).scalars().all()
            if audited:
                break
            await asyncio.sleep(.2)
        assert len(audited) == 1
        assert audited[0]['payload']['artifact_hash'] == state['A']['artifact_hash']
        assert audited[0]['payload']['openchs']['group'] == 'SYNTHETIC-DIP-A'
        async with sessions() as session:
            assert await session.scalar(text('SELECT count(*) FROM dip_submission_outbox')) == 0
        result = {'test_only': True, 'production_ready': False, 'business_source': 'synthetic_transaction_fixture',
                  'rollback_atomic': True, 'commit_before_publish': True, 'non_superuser': True,
                  'tenant_context_required': True, 'duplicate_idempotent': True, 'conflict_rolls_back': True,
                  'cross_tenant_insert_blocked': True, 'missing_puback_constraint_enforced': True,
                  'release_filtered': True, 'publish_failure_pending': True, 'puback_loss_recovered': True,
                  'concurrent_relay_single_delivery': True, 'audit_rows_for_request': len(audited),
                  'attempts': row['attempts'], 'puback_seq': row['puback_seq']}
        save(args.output/'input-outbox-check.json', result)
        print(json.dumps(result))
    finally:
        await engine.dispose()
        await nc.close()
        await admin.close()


def uuid_from(value):
    from uuid import UUID
    return UUID(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--unicare', type=Path, required=True)
    parser.add_argument('--deps', action='append', default=[])
    args = parser.parse_args()
    args.output, args.unicare = args.output.resolve(), args.unicare.resolve()
    sys.path[:0] = [str(args.unicare/'shared/sdk'), str(args.unicare), *args.deps]
    state = json.loads((args.output/'deployment.json').read_text())
    if state.get('submission_relays'):
        raise ValueError('Run fault-injection checks before deploying source relays; use relay --probe for live checks')
    if not owned_containers(args.output, state) or state.get('active_versions') != ['A', 'B']:
        raise ValueError('Requires a live, owned v3 routing rehearsal')
    asyncio.run(exercise(args, state))


if __name__ == '__main__':
    main()
