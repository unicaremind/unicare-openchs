"""Renew an owned test release and verify HTTP/Temporal recovery end to end.

Requires an existing run_dip_worker_rehearsal deployment with NHSA tables and a
labelled PostgreSQL-backed Temporal server. Never reads production env files.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from run_dip_worker_rehearsal import save

ROOT = Path(__file__).resolve().parents[1]


def docker(*args):
    return subprocess.check_output(['docker', *map(str, args)], text=True).strip()


def runtime(args):
    import asyncio
    env = json.loads(args.worker_env.read_text())
    os.environ.update(env)
    if args.runtime == 'check':
        from check_nhsa_http_chain import run
        asyncio.run(run(args))
    elif args.runtime == 'nhsa':
        from nhsa_recovery_worker import run
        asyncio.run(run(args.evidence))
    else:
        import worker
        asyncio.run(worker.run_worker(args.runtime))


def summarize(folder, scenario):
    report = json.loads((folder/f'{scenario}-http-chain-check.json').read_text())
    assert report['status'] == 'passed'
    rid = report['request_id']
    starts = sorted([json.loads(p.read_text()) for p in folder.glob(f'{rid}-*-start.json')],
                    key=lambda v: v['attempt'])
    expected = [1] if scenario == 'baseline' else [1, 2]
    assert [v['attempt'] for v in starts] == expected
    for name in ('request_id', 'payload_hash', 'workflow_id', 'run_id', 'activity_id'):
        assert len({v[name] for v in starts}) == 1, name
    assert all(v['request_id'] == rid and v['valid_trace'] for v in starts)
    if len(starts) == 2:
        assert starts[0]['span_id'] != starts[1]['span_id']
    if scenario == 'rollback':
        failed = json.loads((folder/f'{rid}-1-failed.json').read_text())
        assert failed['after'] == dict(outbox=None, pipeline_runs=0)
        assert starts[1]['before'] == dict(outbox=None, pipeline_runs=0)
    if scenario == 'timeout':
        assert not (folder/f'{rid}-1-staged.json').exists()
        assert starts[1]['before'] == dict(outbox=None, pipeline_runs=0)
    if scenario == 'crash':
        first = json.loads((folder/f'{rid}-1-committed.json').read_text())['after']
        last = json.loads((folder/f'{rid}-2-committed.json').read_text())['after']
        # Relay delivery can progress, but original envelope and hash must never change.
        assert first['outbox']['envelope'] == last['outbox']['envelope']
        assert first['outbox']['envelope_hash'] == last['outbox']['envelope_hash']
        assert last['pipeline_runs'] == first['pipeline_runs'] + 1
        assert starts[1]['before']['outbox']['envelope'] == first['outbox']['envelope']
    report.update(activity_attempts=expected, retry_uuid_stable=True, payload_stable=True,
                  valid_otel_spans=True, retry_span_changed=len(starts) == 2,
                  activity_retry_verified=scenario != 'baseline',
                  process_recovery_verified=scenario == 'crash')
    return report


def orchestrate(args):
    args.output, args.unicare = args.output.resolve(), args.unicare.resolve()
    state = json.loads((args.output/'deployment.json').read_text())
    if state.get('test_only') is not True or state.get('stopped'):
        raise ValueError('Requires an owned running test deployment')
    ids = docker('ps', '-aq', '--filter', 'label=openchs.test_rehearsal='+str(args.output)).splitlines()
    owned = [json.loads(docker('inspect', x))[0] for x in ids]
    by_name = {c['Name'].lstrip('/'): c for c in owned}
    temporal = by_name.get(args.temporal_container)
    if temporal is None or not temporal['State']['Running']:
        raise ValueError('Owned Temporal server must be running')
    args.temporal_port = int(temporal['NetworkSettings']['Ports']['7233/tcp'][0]['HostPort'])
    for name in state['containers']:
        if name not in by_name or not by_name[name]['State']['Running']:
            raise ValueError('Owned PostgreSQL/NATS must be running')
    env = json.loads((args.output/'A/worker-env.json').read_text())
    registry = json.loads((args.output/'A/release.json').read_text())
    if registry['environment'] != 'test' or registry['production_ready'] is not False:
        raise ValueError('Not a test registry')
    sys.path.insert(0, str(ROOT/'tests'))
    from dip_signing_support import signed_worker_env
    from dip_release_registry import sign_registry

    args.evidence = args.output/('recovery-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid4().hex[:6])
    args.evidence.mkdir(mode=0o700)
    fresh, signed, private = signed_worker_env(args.evidence, registry['config'])
    signed['registry_revision'] = registry['registry_revision']
    save(args.evidence/'release.json', sign_registry(signed, private, key_id='test-key'))
    del private
    fresh['DIP_TEST_REGISTRY_REVISION'] = signed['registry_revision']
    env.update(fresh)
    env.update(DATA_API_DATABASE_URL=env['DIP_SHADOW_OUTBOX_DATABASE_URL'].replace('postgresql+asyncpg', 'postgresql+psycopg2'),
        DIP_NHSA_SUBMISSION_ENABLED='true', UNICARE_NHSA_WRITE_POLICY='off', UNICARE_PROFILE='test',
        TEMPORAL_HOST='127.0.0.1', TEMPORAL_PORT=str(args.temporal_port), TEMPORAL_NAMESPACE='default',
        DIP_SUBMISSION_RELAY_ENABLED='true', DIP_SUBMISSION_DATABASE_URL=env['DIP_SHADOW_OUTBOX_DATABASE_URL'],
        DIP_SUBMISSION_RELAY_POLL_SECONDS='0.1', PYTHONDONTWRITEBYTECODE='1', ENVIRONMENT='test',
        REDIS_URL='', OTEL_TRACES_EXPORTER='none', OTEL_METRICS_EXPORTER='none', OTEL_LOGS_EXPORTER='none')
    args.worker_env = args.evidence/'worker-env.json'
    save(args.worker_env, env)
    report = dict(status='running', test_only=True, production_ready=False,
                  release_expires_at=signed['expires_at'], scenarios=[], containers=[], restarted=[])
    save(args.evidence/'report.json', report)
    print(json.dumps(dict(evidence=str(args.evidence), status='starting')), flush=True)
    # Avoid old (expired-key) workers competing for the same durable queues.
    for item in owned:
        name = item['Name'].lstrip('/')
        if item['State']['Running'] and name not in state['containers'] and name != args.temporal_container and '-http-' not in name:
            docker('stop', '-t', '3', name)

    def launch(mode, scenario='baseline'):
        name = 'dip-rehearsal-nhsa-'+mode.replace('_', '-')+'-'+uuid4().hex[:8]
        command = ['run', '-d', '--name', name, '--network', 'host', '--read-only', '--tmpfs', '/tmp',
            '--user', f'{os.getuid()}:{os.getgid()}',
            '--no-healthcheck', '--label', 'openchs.test_rehearsal='+str(args.output), '--entrypoint', 'python',
            '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'PYTHONPATH='+':'.join(map(str, [ROOT/'scripts',
                args.unicare/'services/platform/data_api', args.unicare/'shared/sdk', args.unicare]))]
        for path in [ROOT/'scripts', ROOT/'schemas', *[args.unicare/p for p in
                    ('shared', 'kernel', 'domain', 'unicare_kernel', 'services/platform/data_api')]]:
            command += ['-v', f'{path}:{path}:ro']
        command += ['-v', f'{args.output}:{args.output}', state['image_id'], str(Path(__file__).resolve()),
            '--runtime', mode, '--output', str(args.output), '--evidence', str(args.evidence),
            '--worker-env', str(args.worker_env), '--temporal-port', str(args.temporal_port), '--scenario', scenario]
        docker(*command)
        report['containers'].append(name)
        save(args.evidence/'report.json', report)
        return name

    try:
        launch('dip_shadow')
        launch('dip_submission_relay')
        worker_name = launch('nhsa')
        for scenario in ('baseline', 'rollback', 'timeout', 'crash'):
            check = launch('check', scenario)
            deadline = time.monotonic()+150
            restarted = False
            while time.monotonic() < deadline:
                ws = json.loads(docker('inspect', '--format', '{{json .State}}', worker_name))
                if not ws['Running']:
                    if scenario != 'crash' or ws['ExitCode'] != 86 or restarted:
                        raise RuntimeError('NHSA worker stopped unexpectedly')
                    report['restarted'].append(dict(container=worker_name, exit_code=86,
                        finished_at=ws['FinishedAt']))
                    docker('start', worker_name)
                    restarted = True
                cs = json.loads(docker('inspect', '--format', '{{json .State}}', check))
                if not cs['Running']:
                    if cs['ExitCode'] != 0:
                        raise RuntimeError(f'{scenario} check failed; see container logs')
                    if scenario == 'crash' and not restarted:
                        raise RuntimeError('Crash was not observed')
                    report['scenarios'].append(summarize(args.evidence, scenario))
                    save(args.evidence/'report.json', report)
                    print(json.dumps(dict(scenario=scenario, status='passed')), flush=True)
                    break
                time.sleep(.5)
            else:
                raise RuntimeError('Scenario timed out')
        report['status'] = 'passed'
    except Exception as exc:
        report.update(status='failed', error=str(exc))
        raise
    finally:
        for name in reversed(report['containers']):
            logs = subprocess.run(['docker', 'logs', name], capture_output=True)
            (args.evidence/(name+'.log')).write_bytes(logs.stdout+logs.stderr)
            docker('stop', '-t', '3', name)
        report['source_hashes'] = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (
            Path(__file__), ROOT/'scripts/nhsa_recovery_worker.py', ROOT/'scripts/check_nhsa_http_chain.py',
            ROOT/'scripts/prepare_nhsa_source_snapshot.py',
            ROOT/'scripts/nhsa_test_source.py',
            args.unicare/'domain/data_api/orchestrator/workflows/nhsa/nhsa_materialization_workflow.py',
            args.unicare/'shared/sdk/unicare_sdk/data/semantics/dip_submission_outbox.py')}
        save(args.evidence/'report.json', report)
        print(json.dumps(dict(status=report['status'], report=str(args.evidence/'report.json'))), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--unicare', type=Path)
    parser.add_argument('--temporal-container', default='dip-rehearsal-temporal-chain')
    parser.add_argument('--temporal-port', type=int)
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--worker-env', type=Path)
    parser.add_argument('--scenario', default='baseline')
    parser.add_argument('--runtime', choices=['check', 'nhsa', 'dip_shadow', 'dip_submission_relay'])
    args = parser.parse_args()
    if args.runtime:
        runtime(args)
    else:
        if args.unicare is None:
            parser.error('--unicare required')
        orchestrate(args)
