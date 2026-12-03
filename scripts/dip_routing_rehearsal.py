"""Live release routing assertions for the isolated full-worker rehearsal."""
import asyncio
import json
import sys
from uuid import uuid4


async def exercise_routing(*, args, state, processes, launch, stop, worker,
                           service, producers, admin, nc, input_stream, history):
    async def info(version):
        return await nc.jetstream().consumer_info(input_stream, producers[version].route.durable)

    async def audit_for(event, version, expected_rows, receipt):
        for _ in range(200):
            rows = [json.loads(row['envelope']) for row in await admin.fetch(
                'SELECT envelope FROM dip_shadow_audit ORDER BY received_at')]
            consumer = await info(version)
            found = [row for row in rows if row['causation_id'] == event['event_id']]
            if (len(rows) == expected_rows and len(found) == 1
                    and consumer.ack_floor.stream_seq >= receipt['sequence']):
                break
            await asyncio.sleep(.1)
        else:
            raise RuntimeError('Routed input did not commit and acknowledge')
        assert found[0]['payload']['artifact_hash'] == state[version]['artifact_hash']
        assert found[0]['payload']['openchs']['group'] == 'SYNTHETIC-DIP-' + version
        assert rows[:len(history)] == history
        return consumer, rows

    def event(version):
        return producers[version].prepare(request_id=str(uuid4()), encounter_id='SYNTHETIC-ROUTING',
                                          case={'principal_diagnosis': 'A09.0'})

    def start(version, name):
        env = json.loads((args.output/version/'worker-env.json').read_text())
        child = launch([sys.executable, str(service/'worker.py'), 'dip_shadow'],
                       env, args.output/(name+'.log'), service)
        processes.append(child)
        return child

    await asyncio.to_thread(stop, worker)
    backlog = event('A')
    receipt_a = await producers['A'].publish(backlog)
    worker_b = start('B', 'routed_B')
    fresh_b = event('B')
    receipt_b = await producers['B'].publish(fresh_b)
    b_info, _ = await audit_for(fresh_b, 'B', 4, receipt_b)
    a_info = await info('A')
    assert a_info.num_pending == 1 and a_info.num_ack_pending == 0
    assert a_info.ack_floor.stream_seq == 4
    assert worker_b.poll() is None
    stages = [{'stage': 'B_progresses_while_A_backlogged', 'audit_rows': 4,
               'A_pending': a_info.num_pending, 'A_ack_seq': a_info.ack_floor.stream_seq,
               'B_ack_seq': b_info.ack_floor.stream_seq}]

    worker_a = start('A', 'routed_A_recovery')
    a_info, _ = await audit_for(backlog, 'A', 5, receipt_a)
    assert a_info.num_pending == 0 and a_info.num_ack_pending == 0
    stages.append({'stage': 'A_recovers_own_backlog', 'audit_rows': 5,
                   'A_ack_seq': a_info.ack_floor.stream_seq})
    next_b = event('B')
    receipt = await producers['B'].publish(next_b)
    b_info, _ = await audit_for(next_b, 'B', 6, receipt)
    assert worker_a.poll() is None and worker_b.poll() is None
    stages.append({'stage': 'A_and_B_live_together', 'audit_rows': 6,
                   'B_ack_seq': b_info.ack_floor.stream_seq})
    state['active_versions'] = ['A', 'B']
    return worker_a, stages
