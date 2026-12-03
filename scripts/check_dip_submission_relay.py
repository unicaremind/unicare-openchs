"""Deploy and verify standalone DIP source relays on an owned test instance.

Requires check_dip_input_outbox.py first. Uses synthetic business transactions;
does not call relay_once in this process. --probe rechecks retained relays.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

from check_dip_worker_rehearsal import owned_containers
from run_dip_worker_rehearsal import docker, save, start_container, stop


async def exercise(args, state):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
    from unicare_sdk.data.semantics.dip_submission_outbox import DIPSubmissionOutbox

    tenant = state['tenant']
    envs = {v: json.loads((args.output/v/'worker-env.json').read_text()) for v in ('A', 'B')}
    producers = {v: DIPShadowSubmitter(None, env) for v, env in envs.items()}
    engine = create_async_engine(envs['A']['DIP_SHADOW_OUTBOX_DATABASE_URL'], pool_size=1, max_overflow=0)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    processes, relays = [], {}
    succeeded = False

    async def bind(session):
        await session.execute(text("SELECT set_config('app.current_tenant_id',:t,true)"), {'t': tenant})

    async def stage(version):
        event = producers[version].prepare(request_id=str(uuid4()), encounter_id='SYNTHETIC-RELAY',
                                           case={'principal_diagnosis': 'A09.0'})
        async with sessions() as session:
            async with session.begin():
                await bind(session)
                await session.execute(text('INSERT INTO dip_test_source_business VALUES (:t,CAST(:id AS UUID),:n)'),
                    {'t': tenant, 'id': event['event_id'], 'n': 'relay-process-test'})
                await DIPSubmissionOutbox(producers[version]).enqueue(session, event)
        return event

    async def row(event):
        async with sessions() as session:
            async with session.begin():
                await bind(session)
                return (await session.execute(text('SELECT status,attempts,puback_seq FROM dip_submission_outbox '
                    'WHERE event_id=CAST(:id AS UUID)'), {'id': event['event_id']})).mappings().one()

    async def delivered(event, version):
        for _ in range(200):
            if version in relays and relays[version].poll() is not None:
                raise RuntimeError('Source relay process exited; inspect private logs')
            receipt = await row(event)
            async with sessions() as session:
                async with session.begin():
                    await bind(session)
                    audit = (await session.execute(text("SELECT envelope FROM dip_shadow_audit WHERE "
                        "envelope->>'causation_id'=:id"), {'id': event['event_id']})).scalars().all()
            if receipt['status'] == 'delivered' and len(audit) == 1:
                assert audit[0]['payload']['artifact_hash'] == state[version]['artifact_hash']
                assert audit[0]['payload']['openchs']['group'] == 'SYNTHETIC-DIP-' + version
                return {'version': version, 'attempts': receipt['attempts'],
                        'puback_seq': receipt['puback_seq'], 'audit_rows': 1}
            await asyncio.sleep(.1)
        raise RuntimeError('Source relay did not persist a PubAck and matching audit')

    def start(version, name):
        env = dict(envs[version], DIP_SUBMISSION_RELAY_ENABLED='true',
                   DIP_SUBMISSION_DATABASE_URL=envs[version]['DIP_SHADOW_OUTBOX_DATABASE_URL'],
                   DIP_SUBMISSION_RELAY_POLL_SECONDS='0.1')
        save(args.output/version/'relay-env.json', env)
        service = args.unicare/'services/platform/data_api'
        child = start_container([sys.executable, str(service/'worker.py'), 'dip_submission_relay'],
                                env, args.output/(name+'.log'), service, args, state)
        processes.append(child)
        relays[version] = child
        return child

    try:
        if args.probe:
            checks = [await delivered(await stage(version), version) for version in ('A', 'B')]
            result = {'test_only': True, 'production_ready': False,
                      'checked_at': datetime.now(timezone.utc).isoformat(), 'checks': checks,
                      'external_relay_processes': True, 'business_source': 'synthetic_transaction_fixture'}
            save(args.output/'relay-live-check.json', result)
        else:
            a = await stage('A')
            start('B', 'submission_B')
            b = await delivered(await stage('B'), 'B')
            a_pending = await row(a)
            assert a_pending['status'] == 'pending' and a_pending['attempts'] == 0
            start('A', 'submission_A')
            recovered_a = await delivered(a, 'A')
            await asyncio.to_thread(stop, relays['A'], crash=True)
            after_crash = await stage('A')
            assert (await row(after_crash))['status'] == 'pending'
            start('A', 'submission_A_restart')
            crash_recovered = await delivered(after_crash, 'A')
            await asyncio.to_thread(docker, 'stop', '-t', '25', relays['B'].name)
            exit_code = int(docker('inspect', '--format', '{{.State.ExitCode}}', relays['B'].name))
            assert exit_code == 0
            after_stop = await stage('B')
            assert (await row(after_stop))['status'] == 'pending'
            start('B', 'submission_B_restart')
            graceful_recovered = await delivered(after_stop, 'B')
            state['submission_relays'] = {v: child.name for v, child in relays.items()}
            save(args.output/'deployment.json', state)
            result = {'test_only': True, 'production_ready': False,
                      'checked_at': datetime.now(timezone.utc).isoformat(),
                      'worker_entry': 'worker.py dip_submission_relay',
                      'business_source': 'synthetic_transaction_fixture',
                      'release_isolation': True, 'A_recovered': recovered_a, 'B_delivered': b,
                      'crash_restart_recovered': crash_recovered, 'graceful_exit_code': exit_code,
                      'graceful_restart_recovered': graceful_recovered,
                      'retained_relays': ['A', 'B']}
            save(args.output/'relay-process-check.json', result)
        succeeded = True
        print(json.dumps(result))
    finally:
        if not succeeded and not args.probe:
            for process in reversed(processes):
                await asyncio.to_thread(stop, process)
            state['submission_relays'] = {}
            save(args.output/'deployment.json', state)
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--unicare', type=Path, required=True)
    parser.add_argument('--deps', action='append', default=[])
    parser.add_argument('--probe', action='store_true')
    args = parser.parse_args()
    args.output, args.unicare = args.output.resolve(), args.unicare.resolve()
    sys.path[:0] = [str(args.unicare/'shared/sdk'), str(args.unicare), *args.deps]
    state = json.loads((args.output/'deployment.json').read_text())
    owned = owned_containers(args.output, state)
    if state.get('stopped') or state.get('active_versions') != ['A', 'B']:
        raise ValueError('Requires an owned, active A/B routing deployment')
    expected = state.get('submission_relays', {})
    if args.probe:
        running = {item['Name'].lstrip('/') for item in owned if item['State']['Running']}
        if set(expected) != {'A', 'B'} or not set(expected.values()) <= running:
            raise ValueError('Both retained source relays must be running')
    elif expected:
        raise ValueError('Source relays already configured; use --probe')
    asyncio.run(exercise(args, state))


if __name__ == '__main__':
    main()
