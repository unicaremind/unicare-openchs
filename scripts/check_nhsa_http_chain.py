"""Real HTTP router -> JetStream dispatcher -> Temporal -> DIP audit rehearsal.

Runs inside the rehearsal image with explicit environment and owned deployment.
The minimal FastAPI host uses the real NHSA router/dependencies, not production
authentication middleware. Requires provisioned NHSA tables and running workers.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
from uuid import uuid4

from run_dip_worker_rehearsal import save
from nhsa_test_source import deliver, install_test_gate, issue, manifest_header


def provision_source(tenant, scenario, evidence):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    token = uuid4().hex[:12]
    source = dict(encounter_id='SYNTHETIC-HTTP-'+token,
        diagnoses=[dict(code='A09.0', is_primary=True, coding_system='synthetic', coding_version='test')],
        procedures=[], diagnoses_complete=True, procedures_complete=True,
        dictionary_systems={'diagnosis': 'synthetic', 'procedure': 'synthetic'},
        dictionary_versions={'diagnosis': 'test', 'procedure': 'test'},
        source_revision='synthetic-'+token)
    snapshot = dict(schema_version='nhsa-dip-source-snapshot/v1',
        provider_id='synthetic-rehearsal-provider', tenant_id=tenant,
        source_batch_id=f'nhsa-test-{scenario}-'+token,
        groups=[dict(source_table='就诊信息', rows=[dict(mdtrt_id=source['encounter_id'],
            psn_no='SYNTHETIC-P-'+token, medins_code='SYNTHETIC-O', med_type='21',
            begntime='2026-01-10 08:30:00', endtime='2026-01-18 10:00:00', ipt_days='8', dscg_way='1')])],
        dip_source=source, dip_request_id=str(uuid4()))
    private = Ed25519PrivateKey.generate()
    raw, manifest = issue(snapshot, private)
    public = private.public_key()
    del private
    (evidence/f'{scenario}-source-snapshot.json').write_bytes(raw)
    save(evidence/f'{scenario}-source-manifest.json', manifest)
    (evidence/f'{scenario}-source-public.pem').write_bytes(public.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return public


async def run(args):
    import asyncpg
    import httpx
    import nats
    from nats.js.api import StreamConfig, ConsumerConfig, AckPolicy
    import uvicorn
    from fastapi import FastAPI
    from app.api.v1.nhsa import router
    from app.projections.command_dispatcher import ThinCommandDispatcher
    from app.projections.data_api_temporal_handlers import build_data_api_temporal_handlers
    from app.projections.jetstream_command_consumer import make_jetstream_command_handler
    from unicare_sdk.infra.temporal.client import TemporalClient, TemporalConfig
    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter

    state = json.loads((args.output/'deployment.json').read_text())
    if state.get('test_only') is not True:
        raise ValueError('Only a test deployment is supported')
    tenant = state['tenant']
    env = json.loads((args.output/'A/worker-env.json').read_text())
    evidence = getattr(args, 'evidence', None) or args.output
    scenario = getattr(args, 'scenario', 'baseline')
    report_path = evidence/f'{scenario}-http-chain-check.json'
    history_path = evidence/f'{scenario}-workflow-history.json'
    if getattr(args, 'worker_env', None):
        env = json.loads(args.worker_env.read_text())
    producer = DIPShadowSubmitter(None, env)
    registry = json.loads(Path(env['DIP_TEST_REGISTRY_PATH']).read_text())
    expiry = datetime.fromisoformat(registry['expires_at'].replace('Z', '+00:00'))
    if (expiry - datetime.now(timezone.utc)).total_seconds() < 300:
        raise ValueError('Need at least 5 minutes of signed test release lifetime')
    save(report_path, dict(status='running', production_ready=False))
    nc = await nats.connect(env['NATS_URL'], max_reconnect_attempts=0)
    conn = await asyncpg.connect(host='127.0.0.1', port=state['pg_port'], user=state['role'], database='postgres')
    tc = TemporalClient(TemporalConfig(host='127.0.0.1', port=args.temporal_port, namespace='default'))
    server = server_task = sub = None
    sock = socket.socket()
    try:
        await tc.connect()
        subject = tenant+'.data.nhsa.materialize.submit'
        try:
            stream = await nc.jetstream().find_stream_name_by_subject(subject)
        except nats.js.errors.NotFoundError:
            stream = 'NHSA_COMMAND_'+uuid4().hex[:10].upper()
            await nc.jetstream().add_stream(StreamConfig(name=stream, subjects=[subject], storage='file'))
        dispatcher = ThinCommandDispatcher(nc, build_data_api_temporal_handlers(tc))
        sub = await nc.jetstream().subscribe(subject, stream=stream, durable='nhsa-command-test',
            cb=make_jetstream_command_handler(dispatcher), manual_ack=True,
            config=ConsumerConfig(ack_policy=AckPolicy.EXPLICIT, ack_wait=900, max_deliver=5))
        received = []
        async def result_event(msg):
            received.append(json.loads(msg.data))
        await nc.subscribe(subject+'.*', cb=result_event)
        app = FastAPI()
        app.state.nats_client = nc
        source_public = provision_source(tenant, scenario, evidence)
        install_test_gate(app, public_key=source_public, tenant=tenant, environment='test')
        app.include_router(router, prefix='/api/v1')
        sock.bind(('127.0.0.1', 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level='error', lifespan='off'))
        server_task = asyncio.create_task(server.serve(sockets=[sock]))
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(.05)
        else:
            raise RuntimeError('HTTP startup timed out')
        async with httpx.AsyncClient(trust_env=False) as http:
            endpoint = f'http://127.0.0.1:{sock.getsockname()[1]}/api/v1/data/nhsa/materialize'
            # Fail before the route can publish a command.
            rejected = []
            manifest = json.loads((evidence/f'{scenario}-source-manifest.json').read_text())
            for name, headers in (
                ('missing_signature', {'x-tenant-id': tenant}),
                ('cross_tenant', {'x-tenant-id': 'different-test-tenant',
                                  'x-nhsa-test-source': manifest_header(manifest)}),
                ('altered_body', {'x-tenant-id': tenant, 'x-nhsa-test-source': manifest_header(manifest)}),
            ):
                response = await http.post(endpoint, json={}, headers=headers)
                assert response.status_code == 401
                rejected.append(name)
            body, source_receipt, command = await deliver(evidence, scenario, http=http,
                endpoint=endpoint, public_key=source_public, tenant=tenant, environment='test')
            rid = body['dip_request_id']
            save(evidence/f'{scenario}-request.json', body)
            save(evidence/f'{scenario}-source-intake.json', source_receipt)
            save(evidence/f'{scenario}-command.json', command)
        for _ in range(180):
            matches = [e for e in received if e['payload'].get('command_id') == command['command_id']]
            if matches:
                break
            await asyncio.sleep(.5)
        else:
            raise RuntimeError('Command result timed out')
        if matches[-1]['payload']['status'] != 'completed':
            workflow_id = ('data-api-'+tenant.replace('.', '_').replace('-', '_')+
                           '-data-nhsa-materialize-submit-'+command['command_id'])
            history = await tc._client.get_workflow_handle(workflow_id).fetch_history()
            save(history_path, json.loads(history.to_json()))
            save(report_path, dict(status='failed', test_only=True,
                production_ready=False, command_id=command['command_id'], workflow_id=workflow_id,
                request_id=rid, command_result=matches[-1]['payload'],
                activity_retry_verified=False, process_recovery_verified=False))
            raise RuntimeError('Workflow failed; see saved command result and Temporal history')
        outcome = matches[-1]['payload']['result']
        assert outcome['committed'] and outcome['status'] == 'completed'
        for _ in range(100):
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.current_tenant_id',$1,true)", tenant)
                row = await conn.fetchrow('SELECT envelope,envelope_hash,status,attempts,puback_stream,puback_seq '
                    'FROM dip_submission_outbox WHERE event_id=$1', rid)
                audits = await conn.fetch("SELECT envelope FROM dip_shadow_audit WHERE envelope->>'causation_id'=$1", rid)
            if row and row['status'] == 'delivered' and len(audits) == 1:
                break
            await asyncio.sleep(.2)
        else:
            raise RuntimeError('Source delivery or persistent audit missing')
        assert row['puback_stream'] == env['DIP_SHADOW_INPUT_STREAM'] and row['puback_seq'] > 0
        envelope = json.loads(row['envelope'])
        audit = json.loads(audits[0]['envelope'])
        assert envelope['event_id'] == rid and audit['causation_id'] == rid
        assert audit['payload']['artifact_hash'] == state['A']['artifact_hash']
        assert audit['payload']['openchs']['group'] == 'SYNTHETIC-DIP-A'
        extensions = envelope['payload']['case']['extensions']
        snapshot_hash = hashlib.sha256((evidence/f'{scenario}-source-snapshot.json').read_bytes()).hexdigest()
        assert extensions['source.content_hash'] == snapshot_hash
        assert extensions['source.revision'] == body['dip_source']['source_revision']
        assert hashlib.sha256(producer._encode(envelope)).hexdigest() == row['envelope_hash']
        js = nc.jetstream()
        message = await js.get_msg(row['puback_stream'], seq=row['puback_seq'])
        assert json.loads(message.data) == envelope
        dip_consumer = await js.consumer_info(env['DIP_SHADOW_INPUT_STREAM'], producer.route.durable)
        assert dip_consumer.ack_floor.stream_seq >= row['puback_seq']
        command_consumer = await js.consumer_info(stream, 'nhsa-command-test')
        assert command_consumer.ack_floor.stream_seq >= 1
        identity = await conn.fetchrow('SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user')
        assert not identity['rolsuper'] and not identity['rolbypassrls']
        history = await tc._client.get_workflow_handle(outcome['workflow_id']).fetch_history()
        save(history_path, json.loads(history.to_json()))
        report = dict(status='passed', test_only=True, production_ready=False, synthetic_inputs=True,
            http_host='actual router with pinned Ed25519 test source gate; production auth middleware excluded',
            dispatcher='actual ThinCommandDispatcher + SDK TemporalClient',
            command_id=command['command_id'], workflow_id=outcome['workflow_id'], request_id=rid,
            result=outcome, source_envelope_hash=row['envelope_hash'],
            source_outbox_status=row['status'], source_outbox_attempts=row['attempts'],
            puback_stream=row['puback_stream'], puback_seq=row['puback_seq'],
            jetstream_message_readback=True, audit_rows=len(audits),
            source_snapshot_sha256=snapshot_hash, source_snapshot_bound_to_outbox=True,
            test_source_authenticated=True, test_source_inventory_verified=True,
            automatic_source_producer=True, rejected_source_requests=rejected,
            dip_ack_floor=dip_consumer.ack_floor.stream_seq,
            command_ack_floor=command_consumer.ack_floor.stream_seq,
            non_superuser=True, activity_retry_verified=False, process_recovery_verified=False,
            scenario=scenario, release_expires_at=registry['expires_at'],
            completed_at=datetime.now(timezone.utc).isoformat(),
            release_registry_sha256=hashlib.sha256(Path(env['DIP_TEST_REGISTRY_PATH']).read_bytes()).hexdigest(),
            policy_mode='off', harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        save(report_path, report)
        print(json.dumps(report))
    except Exception as exc:
        path = report_path
        report = json.loads(path.read_text())
        if report.get('status') == 'running':
            save(path, dict(status='failed', test_only=True, production_ready=False,
                            error_type=type(exc).__name__))
        raise
    finally:
        if server:
            server.should_exit = True
        if server_task:
            await server_task
        sock.close()
        if sub:
            await sub.unsubscribe()
        await tc.close()
        await conn.close()
        await nc.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--temporal-port', type=int, required=True)
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--worker-env', type=Path)
    parser.add_argument('--scenario', choices=['baseline', 'rollback', 'timeout', 'crash'], default='baseline')
    asyncio.run(run(parser.parse_args()))
