"""Provider-neutral test CI entrypoint: regressions, fresh stack, report, cleanup.

Works as a command step in a Gitee-connected runner or an optional GitHub mirror.
It does not provision a hosted CI account, publish code or claim a remote run.
"""
import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest

from run_dip_worker_rehearsal import save

ROOT = Path(__file__).resolve().parents[1]
TEST_MODULES = (
    'test_nhsa_ci', 'test_nhsa_test_suite', 'test_nhsa_test_source',
    'test_nhsa_source_snapshot', 'test_dip_shadow_submit',
    'test_dip_submission_relay', 'test_dip_business_input', 'test_dip_worker_signing',
)
SCENARIOS = {'baseline', 'rollback', 'timeout', 'crash'}


def require_unit_success(result):
    if (type(result.get('tests_run')) is not int or result['tests_run'] < 1
            or result.get('status') != 'passed'
            or any(result.get(key) != 0 for key in ('failures', 'errors', 'skipped'))):
        raise ValueError('Regression suite failed, skipped or did not execute')


def require_acceptance(result):
    if (result.get('status') != 'passed' or result.get('cleanup') != 'passed'
            or result.get('test_only') is not True or result.get('production_ready') is not False):
        raise ValueError('Acceptance or cleanup incomplete')
    scenarios = result.get('scenarios', [])
    if len(scenarios) != 4 or {s.get('scenario') for s in scenarios} != SCENARIOS:
        raise ValueError('Recovery scenarios missing or duplicated')
    for item in scenarios:
        if (item.get('status') != 'passed' or item.get('audit_rows') != 1
                or item.get('activity_attempts') != ([1] if item['scenario'] == 'baseline' else [1, 2])
                or any(item.get(key) is not True for key in (
                    'test_source_authenticated', 'test_source_inventory_verified',
                    'automatic_source_producer', 'retry_uuid_stable'))):
            raise ValueError('Recovery evidence incomplete')


def checkout_identity(path):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(path), *args])
    return {'head': git('rev-parse', 'HEAD').decode().strip(),
            'dirty': bool(git('status', '--porcelain', '--untracked-files=normal'))}


def unit_worker(path):
    suite = unittest.defaultTestLoader.loadTestsFromNames(TEST_MODULES)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    summary = {'status': 'passed' if result.wasSuccessful() else 'failed',
               'tests_run': result.testsRun, 'failures': len(result.failures),
               'errors': len(result.errors), 'skipped': len(result.skipped)}
    save(path, summary)
    require_unit_success(summary)


def run(args):
    output, unicare = args.output.resolve(), args.unicare.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {'status': 'running', 'environment': 'test', 'production_ready': False,
              'execution_origin': 'command_runner', 'hosted_ci_verified': False}
    save(output/'ci-summary.json', report)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
        UNICARE_SDK_ROOT=str(unicare/'shared/sdk'),
        PYTHONPATH=os.pathsep.join(map(str, [ROOT/'scripts', ROOT/'tests', *args.deps])))
    try:
        report['checkouts'] = {name: checkout_identity(path) for name, path in (
            ('openchs', ROOT), ('unicare', unicare), ('sdk', unicare/'shared/sdk'))}
        report['python'] = sys.version.split()[0]
        report['dependencies'] = {name: metadata.version(name) for name in (
            'asyncpg', 'SQLAlchemy', 'alembic', 'nats-py', 'cryptography',
            'httpx', 'pydantic', 'jsonschema', 'fastapi')}
        report['entrypoint_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        with (output/'unit.log').open('wb') as log:
            subprocess.run([sys.executable, str(Path(__file__).resolve()), '--unit-worker',
                str(output/'unit-summary.json')], env=env, stdout=log, stderr=subprocess.STDOUT,
                check=True, timeout=120)
        report['unit'] = json.loads((output/'unit-summary.json').read_text())
        require_unit_success(report['unit'])
        print(json.dumps({'unit': 'passed', 'tests_run': report['unit']['tests_run']}), flush=True)
        command = [sys.executable, str(ROOT/'scripts/run_nhsa_test_suite.py'),
            '--output', str(output/'acceptance'), '--unicare', str(unicare), '--image', args.image,
            '--temporal-image', args.temporal_image]
        for path in args.deps:
            command.extend(['--deps', path])
        with (output/'acceptance.log').open('wb') as log:
            subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=900)
        accepted = json.loads((output/'acceptance/summary.json').read_text())
        require_acceptance(accepted)
        report.update(status='passed', acceptance=accepted,
                      acceptance_summary_sha256=hashlib.sha256((output/'acceptance/summary.json').read_bytes()).hexdigest())
    except BaseException as exc:
        report.update(status='failed', error_type=type(exc).__name__)
        raise
    finally:
        if (output/'acceptance/suite-owner.json').exists():
            try:
                subprocess.run([sys.executable, str(ROOT/'scripts/run_nhsa_test_suite.py'),
                    '--output', str(output/'acceptance'), '--cleanup-only'], env=env,
                    stdout=subprocess.DEVNULL, check=True, timeout=120)
                report['cleanup'] = 'passed'
            except BaseException:
                report.update(status='failed', cleanup='failed')
                save(output/'ci-summary.json', report)
                raise
        else:
            report['cleanup'] = 'not_started'
        save(output/'ci-summary.json', report)
        print(json.dumps({'status': report['status'], 'cleanup': report['cleanup'],
                          'report': str(output/'ci-summary.json')}), flush=True)


if __name__ == '__main__':
    def interrupted(signum, frame):
        raise InterruptedError('CI command interrupted')
    signal.signal(signal.SIGTERM, interrupted)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--unicare', type=Path)
    parser.add_argument('--image')
    parser.add_argument('--temporal-image', default='temporalio/auto-setup:1.25.2')
    parser.add_argument('--deps', action='append', default=[])
    parser.add_argument('--unit-worker', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.unit_worker:
        unit_worker(args.unit_worker)
    elif not all((args.output, args.unicare, args.image)):
        parser.error('--output, --unicare and --image required')
    else:
        run(args)
