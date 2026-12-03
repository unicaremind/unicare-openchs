"""Create, exercise and clean an isolated NHSA test stack (Linux + Docker).

Requires an explicit UniCareOS checkout and locally available data-api image.
All clinical inputs, source identities and signing keys are test generated.
"""
import argparse
import hashlib
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from run_dip_worker_rehearsal import docker, save

ROOT = Path(__file__).resolve().parents[1]


def cleanup(output):
    marker = json.loads((output/'suite-owner.json').read_text())
    if marker != {'test_only': True, 'deployment': str(output/'deployment')}:
        raise ValueError('Ownership marker mismatch')
    label = 'openchs.test_rehearsal='+marker['deployment']
    for name in docker('ps', '-aq', '--filter', 'label='+label).splitlines():
        # Recheck immediately before mutation; never use an unlabelled saved ID.
        item = json.loads(docker('inspect', name))[0]
        if item['Config'].get('Labels', {}).get('openchs.test_rehearsal') != marker['deployment']:
            raise ValueError('Container ownership mismatch')
        logs = subprocess.run(['docker', 'logs', name], capture_output=True)
        log_dir = output/'container-logs'
        log_dir.mkdir(mode=0o700, exist_ok=True)
        (log_dir/(name+'.log')).write_bytes(logs.stdout+logs.stderr)
        docker('rm', '-f', name)
    for name in docker('network', 'ls', '-q', '--filter', 'label='+label).splitlines():
        docker('network', 'rm', name)
    if docker('ps', '-aq', '--filter', 'label='+label):
        raise RuntimeError('Test containers remain after cleanup')


def run(args):
    output = args.output.resolve()
    if args.cleanup_only:
        cleanup(output)
        print(json.dumps({'cleanup': 'passed'}))
        return
    if not args.unicare or not args.image:
        raise ValueError('--unicare and --image required')
    unicare = args.unicare.resolve()
    for relative in ('shared/sdk/unicare_sdk/data/semantics/dip_submission_outbox.py',
                     'services/platform/data_api/migrations/versions/035_dip_submission_outbox.py'):
        if not (unicare/relative).is_file():
            raise ValueError('Required UniCareOS integration files missing')
    image_id = docker('image', 'inspect', '--format', '{{.Id}}', args.image)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    deployment = output/'deployment'
    save(output/'suite-owner.json', {'test_only': True, 'deployment': str(deployment)})
    summary = dict(status='running', test_only=True, production_ready=False,
                   image_id=image_id, cleanup='pending', stages=[])
    save(output/'summary.json', summary)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
               PYTHONPATH=os.pathsep.join([str(ROOT/'scripts'), str(ROOT/'tests'),
                   str(unicare/'shared/sdk'), str(unicare), *args.deps]))

    def child(script, *extra, timeout=300):
        with (output/(script+'.log')).open('wb') as log:
            subprocess.run([sys.executable, str(ROOT/'scripts'/script),
                '--output', str(deployment), '--unicare', str(unicare), *map(str, extra)],
                env=env, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=timeout)
        summary['stages'].append(script)
        save(output/'summary.json', summary)
        print(json.dumps({'stage': script, 'status': 'passed'}), flush=True)

    try:
        child('run_dip_worker_rehearsal.py', '--container-processes', '--keep',
              '--release-routing', '--image', image_id,
              *[arg for path in args.deps for arg in ('--deps', path)])
        child('check_dip_input_outbox.py')
        child('check_nhsa_activity_postgres.py')
        state = json.loads((deployment/'deployment.json').read_text())
        tag = uuid4().hex[:12]
        network = 'nhsa-suite-'+tag
        label = 'openchs.test_rehearsal='+str(deployment)
        docker('network', 'create', '--label', label, network)
        docker('network', 'connect', network, state['containers'][0])
        temporal = 'nhsa-suite-temporal-'+tag
        docker('run', '-d', '--name', temporal, '--label', label, '--network', network,
            '-p', '127.0.0.1::7233', '-e', 'DB=postgres12', '-e', 'DB_PORT=5432',
            '-e', 'POSTGRES_SEEDS='+state['containers'][0], '-e', 'POSTGRES_USER=postgres',
            '-e', 'DBNAME=nhsa_temporal_test', '-e', 'VISIBILITY_DBNAME=nhsa_temporal_visibility_test',
            '-e', 'SKIP_ADD_CUSTOM_SEARCH_ATTRIBUTES=true', args.temporal_image)
        address = json.loads(docker('inspect', temporal))[0]['NetworkSettings']['Networks'][network]['IPAddress']+':7233'
        for _ in range(120):
            check = subprocess.run(['docker', 'exec', temporal, 'tctl', '--address',
                address, '--namespace', 'default', 'namespace', 'describe'], capture_output=True, timeout=10)
            if check.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError('Temporal readiness timeout')
        summary['temporal_image_id'] = docker('inspect', '--format', '{{.Image}}', temporal)
        child('run_nhsa_recovery_rehearsal.py', '--temporal-container', temporal)
        reports = list(deployment.glob('recovery-*/report.json'))
        if len(reports) != 1:
            raise ValueError('Expected exactly one recovery report')
        report = json.loads(reports[0].read_text())
        if report['status'] != 'passed' or len(report['scenarios']) != 4:
            raise ValueError('Recovery suite incomplete')
        summary.update(status='passed', recovery_report_sha256=hashlib.sha256(reports[0].read_bytes()).hexdigest(),
            scenarios=[{key: s[key] for key in ('scenario', 'status', 'activity_attempts',
                'test_source_authenticated', 'test_source_inventory_verified',
                'automatic_source_producer', 'retry_uuid_stable', 'audit_rows')}
                for s in report['scenarios']])
    except BaseException as exc:
        summary.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        try:
            cleanup(output)
            summary['cleanup'] = 'passed'
        except Exception:
            summary.update(cleanup='failed', status='failed')
            raise
        finally:
            save(output/'summary.json', summary)
            print(json.dumps({'status': summary['status'], 'cleanup': summary['cleanup'],
                              'report': str(output/'summary.json')}), flush=True)


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise InterruptedError('test suite interrupted')
    signal.signal(signal.SIGTERM, interrupted)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New private evidence directory')
    parser.add_argument('--unicare', type=Path)
    parser.add_argument('--image', help='Prebuilt data-api image; resolved to immutable ID')
    parser.add_argument('--temporal-image', default='temporalio/auto-setup:1.25.2')
    parser.add_argument('--deps', action='append', default=[])
    parser.add_argument('--cleanup-only', action='store_true')
    run(parser.parse_args())
