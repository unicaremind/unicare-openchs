"""Verify native synchronous SQLAlchemy DIP staging on an owned test database.

Run check_dip_input_outbox.py first. Business rows are synthetic; this does not
execute an NHSA activity or a live Temporal workflow.
"""
import argparse
import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

from check_dip_worker_rehearsal import owned_containers
from run_dip_worker_rehearsal import save


def check(args, state):
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
    from unicare_sdk.data.semantics.dip_submission_outbox import DIPSubmissionOutbox

    env = json.loads((args.output/'A/worker-env.json').read_text())
    producer = DIPShadowSubmitter(None, env)
    box = DIPSubmissionOutbox(producer)
    engine = create_engine(make_url(env['DIP_SHADOW_OUTBOX_DATABASE_URL']).set(
        drivername='postgresql+psycopg2'), hide_parameters=True,
        connect_args={'connect_timeout': 5}, pool_size=2, max_overflow=0)
    tenant = state['tenant']

    def bind(session):
        session.execute(text("SELECT set_config('app.current_tenant_id',:t,true)"), {'t': tenant})

    def prepare():
        return producer.prepare(request_id=str(uuid4()), encounter_id='SYNTHETIC-SYNC',
                                case={'principal_diagnosis': 'A09.0'})

    def counts(event):
        with Session(engine) as observer, observer.begin():
            bind(observer)
            return tuple(observer.scalar(text(sql), {'id': event['event_id']}) for sql in (
                'SELECT count(*) FROM dip_test_source_business WHERE id=CAST(:id AS UUID)',
                'SELECT count(*) FROM dip_submission_outbox WHERE event_id=CAST(:id AS UUID)'))

    def business(session, event):
        session.execute(text('INSERT INTO dip_test_source_business VALUES (:t,CAST(:id AS UUID),:n)'),
                        {'t': tenant, 'id': event['event_id'], 'n': 'sync-original'})

    try:
        with Session(engine) as session:
            assert tuple(session.execute(text('SELECT rolsuper,rolbypassrls FROM pg_roles '
                                              'WHERE rolname=current_user')).one()) == (False, False)
        event = prepare()
        with Session(engine) as session:
            try:
                box.enqueue_sync(session, event)
            except ValueError:
                assert not session.in_transaction()
            else:
                raise AssertionError('missing transaction accepted')
            with session.begin():
                try:
                    box.enqueue_sync(session, event)
                except ValueError:
                    pass
                else:
                    raise AssertionError('missing tenant accepted')
        rolled = prepare()
        with Session(engine) as session:
            session.begin()
            bind(session)
            business(session, rolled)
            box.enqueue_sync(session, rolled)
            assert counts(rolled) == (0, 0)
            session.rollback()
        assert counts(rolled) == (0, 0)
        with Session(engine) as session, session.begin():
            bind(session)
            business(session, event)
            box.enqueue_sync(session, event)
            assert counts(event) == (0, 0)  # Independent connection cannot see either row.
        assert counts(event) == (1, 1)
        rebuilt = producer.prepare(request_id=event['event_id'],
                                   encounter_id=event['payload']['encounter_id'],
                                   case=deepcopy(event['payload']['case']))
        assert rebuilt['timestamp'] != event['timestamp']
        with Session(engine) as session, session.begin():
            bind(session)
            box.enqueue_sync(session, rebuilt)
        assert counts(event) == (1, 1)
        with Session(engine) as session, session.begin():
            bind(session)
            original = session.execute(text('SELECT envelope,envelope_hash FROM dip_submission_outbox '
                'WHERE event_id=CAST(:id AS UUID)'), {'id': event['event_id']}).one()
            assert original.envelope == event
            assert original.envelope_hash == hashlib.sha256(producer._encode(event)).hexdigest()
        with Session(engine) as session, session.begin():
            bind(session)
            box.enqueue_sync(session, event)  # Exact envelope replay.
        assert counts(event) == (1, 1)
        conflict = deepcopy(event)
        conflict['payload']['case']['principal_diagnosis'] = 'conflict'
        try:
            with Session(engine) as session, session.begin():
                bind(session)
                session.execute(text("UPDATE dip_test_source_business SET note='must-rollback' "
                                     'WHERE id=CAST(:id AS UUID)'), {'id': event['event_id']})
                box.enqueue_sync(session, conflict)
        except ValueError:
            pass
        else:
            raise AssertionError('conflicting envelope accepted')
        with Session(engine) as session, session.begin():
            bind(session)
            assert session.scalar(text('SELECT note FROM dip_test_source_business WHERE id=CAST(:id AS UUID)'),
                                  {'id': event['event_id']}) == 'sync-original'
            assert session.scalar(text('SELECT status FROM dip_submission_outbox WHERE event_id=CAST(:id AS UUID)'),
                                  {'id': event['event_id']}) == 'pending'
        asyncio.run(deliver(env, event, tenant))
        report = dict(test_only=True, production_ready=False, driver='psycopg2',
                      business_source='synthetic_transaction_fixture',
                      non_superuser=True, missing_transaction_rejected=True,
                      missing_tenant_rejected=True, invisible_before_commit=True,
                      rollback_atomic=True, commit_atomic=True, exact_replay_idempotent=True,
                      rebuilt_sync_idempotent=True, rebuilt_async_idempotent=True,
                      original_envelope_preserved=True, delivered_retry_preserves_receipt=True,
                      conflict_rolls_back_business=True, audit_rows=1)
        save(args.output/'sync-outbox-check.json', report)
        print(json.dumps(report))
    finally:
        engine.dispose()


async def deliver(env, event, tenant):
    import nats
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
    from unicare_sdk.data.semantics.dip_submission_outbox import DIPSubmissionOutbox
    engine = create_async_engine(env['DIP_SHADOW_OUTBOX_DATABASE_URL'])
    nc = None
    try:
        nc = await nats.connect(env['NATS_URL'], max_reconnect_attempts=0)
        sessions = async_sessionmaker(engine)
        producer = DIPShadowSubmitter(nc, env)
        box = DIPSubmissionOutbox(producer)
        async def retry():
            rebuilt = producer.prepare(request_id=event['event_id'],
                encounter_id=event['payload']['encounter_id'], case=deepcopy(event['payload']['case']))
            assert rebuilt['timestamp'] != event['timestamp']
            async with sessions() as session, session.begin():
                await session.execute(text("SELECT set_config('app.current_tenant_id',:t,true)"), {'t': tenant})
                query = text('SELECT envelope,envelope_hash,status,attempts,puback_stream,puback_seq '
                             'FROM dip_submission_outbox WHERE event_id=CAST(:id AS UUID)')
                before = (await session.execute(query, {'id': event['event_id']})).one()
                await box.enqueue(session, rebuilt)
                after = (await session.execute(query, {'id': event['event_id']})).one()
                assert before == after and after.envelope == event
                return after.status
        assert await retry() == 'pending'
        for _ in range(150):
            await box.relay_once(sessions)
            async with sessions() as session, session.begin():
                await session.execute(text("SELECT set_config('app.current_tenant_id',:t,true)"), {'t': tenant})
                rows = (await session.execute(text("SELECT envelope FROM dip_shadow_audit "
                    "WHERE envelope->>'causation_id'=:id"), {'id': event['event_id']})).scalars().all()
            if rows:
                assert len(rows) == 1
                assert rows[0]['payload']['openchs']['group'] == 'SYNTHETIC-DIP-A'
                assert await retry() == 'delivered'
                return
            await asyncio.sleep(.1)
        raise RuntimeError('sync event audit timed out')
    finally:
        if nc is not None:
            await nc.close()
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--unicare', required=True, type=Path)
    parser.add_argument('--deps', action='append', default=[])
    args = parser.parse_args()
    args.output = args.output.resolve()
    sys.path[:0] = [str(args.unicare/'shared/sdk'), str(args.unicare), *args.deps]
    state = json.loads((args.output/'deployment.json').read_text())
    if (state.get('test_only') is not True or state.get('submission_relays')
            or state.get('stopped') or state.get('active_versions') != ['A', 'B']
            or not owned_containers(args.output, state)):
        raise ValueError('Requires owned A/B test deployment without external source relays')
    check(args, state)


if __name__ == '__main__':
    main()
