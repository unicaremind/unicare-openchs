"""Probe or stop only a labelled deployment created by run_dip_worker_rehearsal.

The probe publishes one synthetic event and verifies its durable audit and ACK
using the non-superuser application role. Never prints worker environment values.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from run_dip_worker_rehearsal import save


def owned_containers(folder, state):
    if state.get('test_only') is not True:
        raise ValueError('Not a test deployment')
    found = []
    for name in state['containers'] + state.get('process_containers', []):
        if not name.startswith('dip-rehearsal-'):
            raise ValueError('Unexpected container name')
        probe = subprocess.run(['docker', 'inspect', name], capture_output=True, text=True)
        if probe.returncode:
            if 'No such object' in probe.stderr or 'No such container' in probe.stderr:
                continue
            raise RuntimeError('Cannot inspect rehearsal container')
        item = json.loads(probe.stdout)[0]
        if (item['Config'].get('Labels') or {}).get('openchs.test_rehearsal') != str(folder):
            raise ValueError('Container ownership label mismatch')
        found.append(item)
    return found


async def check(folder, state, unicare, deps):
    import asyncpg
    import httpx
    import nats
    sys.path[:0] = [str(unicare / 'shared/sdk'), str(unicare)]

    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
    version = state['active_version']
    env = json.loads((folder/version/'worker-env.json').read_text())
    producer = DIPShadowSubmitter(None, env)
    registry = json.loads((folder/version/'release.json').read_text())
    expiry = datetime.strptime(registry['expires_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) >= expiry:
        raise ValueError('Test signature expired; create a fresh rehearsal deployment')
    async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
        response = await client.get(state[version]['url'] + '/healthz')
        response.raise_for_status()
        assert response.json()['artifact_hash'] == state[version]['artifact_hash']
    conn = await asyncpg.connect(host='127.0.0.1', port=state['pg_port'],
                                user=state['role'], database='postgres')
    nc = None
    try:
        identity = await conn.fetchrow('SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user')
        assert not identity['rolsuper'] and not identity['rolbypassrls']

        async def snapshot():
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.current_tenant_id', $1, true)", state['tenant'])
                rows = await conn.fetch('SELECT envelope FROM dip_shadow_audit ORDER BY received_at')
                delivered = await conn.fetchval("SELECT count(*) FROM dip_shadow_outbox WHERE status='delivered'")
            return [json.loads(row['envelope']) for row in rows], delivered

        before, _ = await snapshot()
        nc = await nats.connect(env['NATS_URL'])
        request = {'request_id': str(uuid4()), 'encounter_id': 'SYNTHETIC-RETAINED-PROBE',
                   'case': {'principal_diagnosis': 'A09.0'}}
        save(folder/'probe-request.json', request)
        command = [sys.executable, str(Path(__file__).with_name('submit_dip_shadow.py')),
                   '--unicare', str(unicare), '--worker-env', str(folder/version/'worker-env.json'),
                   '--request', str(folder/'probe-request.json'), '--tenant', state['tenant']]
        for path in deps:
            command.extend(['--deps', path])
        submitted = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, timeout=30)
        if submitted.returncode:
            raise RuntimeError('DIP CLI submission failed')
        receipt = json.loads(submitted.stdout)
        assert receipt['status'] == 'queued' and receipt['event_id'] == request['request_id']
        for _ in range(150):
            after, delivered = await snapshot()
            info = await nc.jetstream().consumer_info(env['DIP_SHADOW_INPUT_STREAM'], producer.route.durable)
            matches = [row for row in after if row['causation_id'] == request['request_id']]
            if matches and info.ack_floor.stream_seq >= receipt['sequence'] and delivered == len(after):
                break
            await asyncio.sleep(0.2)
        else:
            raise RuntimeError('Retained worker did not persist and acknowledge the probe')
        assert len(matches) == 1 and len(after) == len(before) + 1
        assert after[:len(before)] == before
        payload = matches[0]['payload']
        assert payload['artifact_hash'] == state[version]['artifact_hash']
        assert payload['openchs']['group'] == 'SYNTHETIC-DIP-' + version
        assert payload['execution_mode'] == 'research'
        result = {'checked_at': datetime.now(timezone.utc).isoformat(), 'test_only': True,
                  'production_ready': False, 'application_role_non_superuser': True,
                  'audit_rows_before': len(before), 'audit_rows_after': len(after),
                  'input_ack_seq': info.ack_floor.stream_seq, 'history_unchanged': True,
                  'producer': 'submit_dip_shadow_cli', 'request_schema_version': producer.route.schema_version,
                  'active_version': version, 'group': payload['openchs']['group'],
                  'artifact_hash': payload['artifact_hash'], 'expires_at': registry['expires_at']}
        save(folder/'retained-check.json', result)
        print(json.dumps(result))
    finally:
        if nc is not None:
            await nc.close()
        await conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--unicare', type=Path)
    parser.add_argument('--deps', action='append', default=[])
    parser.add_argument('--stop', action='store_true', help='Stop/remove only containers with matching ownership labels')
    args = parser.parse_args()
    if not args.stop and args.unicare is None:
        parser.error('--unicare is required for the message probe')
    for path in args.deps:
        sys.path.insert(0, path)
    folder = args.output.resolve()
    state = json.loads((folder/'deployment.json').read_text())
    containers = owned_containers(folder, state)
    if args.stop:
        for item in reversed(containers):
            if item['State']['Running']:
                subprocess.run(['docker', 'stop', '-t', '5', item['Id']], check=True, stdout=subprocess.DEVNULL)
            if not item['HostConfig']['AutoRemove']:
                subprocess.run(['docker', 'rm', item['Id']], check=True, stdout=subprocess.DEVNULL)
        state['stopped'] = True
        save(folder/'deployment.json', state)
        report_path = folder/'report.json'
        if report_path.exists():
            report = json.loads(report_path.read_text())
            report['retained'] = False
            save(report_path, report)
        print('Owned test deployment stopped; reports preserved')
    else:
        expected_running = 4 + len(state.get('active_versions', ['A'])) + len(state.get('submission_relays', {}))
        if state.get('stopped') or sum(item['State']['Running'] for item in containers) != expected_running:
            raise RuntimeError('Expected PostgreSQL, NATS, two HTTP servers and configured active workers')
        asyncio.run(check(folder, state, args.unicare.resolve(), args.deps))


if __name__ == '__main__':
    main()
