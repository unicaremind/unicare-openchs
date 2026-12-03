"""Isolated full-worker DIP test deployment, restart, upgrade and rollback.

Requires Docker and explicit UniCareOS checkout/dependency paths. Creates only
owned localhost test containers. --keep retains a test deployment for inspection;
the saved deployment.json contains the exact process/container identifiers.
Never reads production environment files or uses clinical input workbooks.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def save(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)


def start(command, env, log_path, cwd):
    with log_path.open('ab', buffering=0) as log:
        return subprocess.Popen(command, env=env, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)


class ContainerProcess:
    """Popen-like handle for an owned daemon-managed rehearsal container."""
    def __init__(self, name, log_path):
        self.name, self.log_path = name, log_path
        self.pid = int(docker('inspect', '--format', '{{.State.Pid}}', name))

    def poll(self):
        result = subprocess.run(['docker', 'inspect', '--format', '{{json .State}}', self.name],
                                capture_output=True, text=True)
        if result.returncode:
            return 0
        state = json.loads(result.stdout)
        logs = subprocess.run(['docker', 'logs', self.name], capture_output=True)
        self.log_path.write_bytes(logs.stdout + logs.stderr)
        return None if state['Running'] else state['ExitCode']

    def terminate(self):
        docker('stop', '-t', '5', self.name)

    def kill(self):
        docker('kill', self.name)

    def wait(self, timeout=10):
        return 0  # docker stop/kill waits for termination.


def start_container(command, env, log_path, cwd, args, state):
    name = 'dip-rehearsal-' + log_path.stem.lower() + '-' + uuid4().hex[:8]
    # Keep source mounts scoped; never mount ops/deploy or host environment files.
    mounts = [ROOT/'scripts', ROOT/'schemas', args.output]
    mounts += [args.unicare / part for part in (
        'shared', 'unicare_kernel', 'kernel', 'domain', 'services/platform/data_api')]
    argv = ['run', '-d', '--name', name, '--network', 'host', '--read-only', '--no-healthcheck',
            '--tmpfs', '/tmp', '--label', 'openchs.test_rehearsal=' + str(args.output),
            '--entrypoint', 'python', '-w', str(cwd)]
    for path in mounts:
        argv.extend(['-v', f'{path}:{path}:ro'])
    runtime_env = dict(env)
    runtime_env['PYTHONPATH'] = os.pathsep.join([str(ROOT/'scripts'), str(args.unicare/'shared/sdk'), str(args.unicare)])
    for key, value in runtime_env.items():
        if key == 'PATH':
            continue  # Use the container's Python runtime.
        argv.extend(['-e', f'{key}={value}'])
    docker(*argv, state['image_id'], *command[1:])
    state.setdefault('process_containers', []).append(name)
    save(args.output/'deployment.json', state)
    return ContainerProcess(name, log_path)


def stop(process, *, crash=False):
    if process is not None and process.poll() is None:
        process.kill() if crash else process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


async def exercise(args, state, processes):
    import asyncpg
    import httpx
    import nats
    from nats.js.api import StreamConfig
    from unittest.mock import patch
    from artifact_hash import artifact_hash
    from dip_release_registry import sign_registry
    sdk = args.unicare / 'shared/sdk'
    sys.path[:0] = [str(sdk), str(args.unicare), str(ROOT / 'tests')]
    from dip_signing_support import signed_worker_env
    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter

    admin = await asyncpg.connect(host='127.0.0.1', port=state['pg_port'], user='postgres', database='postgres')
    nc = await nats.connect(f"nats://127.0.0.1:{state['nats_port']}")
    worker = None
    launch = (lambda command, env, log_path, cwd: start_container(command, env, log_path, cwd, args, state)) if args.container_processes else start
    try:
        service = args.unicare / 'services/platform/data_api'
        for filename in ('032_dip_shadow_outbox.py', '033_dip_shadow_audit.py'):
            migration = load_module(filename[:-3], service / 'migrations/versions' / filename)
            statements = []
            with patch.object(migration.op, 'execute', statements.append):
                migration.upgrade()
            for statement in statements:
                await admin.execute(statement)
        role = 'dip_app_' + uuid4().hex[:12]
        await admin.execute(f'CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS')
        await admin.execute(f'GRANT USAGE ON SCHEMA public TO {role}')
        await admin.execute(f'GRANT SELECT,INSERT,UPDATE ON dip_shadow_outbox TO {role}')
        await admin.execute(f'GRANT SELECT,INSERT ON dip_shadow_audit TO {role}')
        tenant = 'dip-rehearsal-' + uuid4().hex[:8]
        input_stream, output_stream = 'DIP_TEST_INPUT', 'DIP_TEST_AUDIT'
        input_subject = tenant + '.dip.shadow.requested'
        for stream, subject in ((input_stream, input_subject), (output_stream, tenant + '.dip.shadow_diff')):
            await nc.jetstream().add_stream(StreamConfig(name=stream, subjects=[subject], storage='file'))
        fixture = load_module('rehearsal_fixture', ROOT / 'tests/test_openchs_http.py')
        manifests, worker_envs = {}, {}
        # Do not inherit credentials or production service environment from the shell.
        base_env = {k: os.environ[k] for k in ('PATH', 'LANG') if k in os.environ}
        base_env.update(PYTHONPATH=os.pathsep.join([str(ROOT/'scripts'), str(sdk), str(args.unicare), *args.deps]),
                        PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1',
                        ENVIRONMENT='test', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OTLP_ENDPOINT='127.0.0.1:4317', OTEL_EXPORTER_OTLP_TIMEOUT='1')
        salt = secrets.token_hex(32)
        for version in ('A', 'B'):
            folder = args.output / version
            package = folder / 'package'
            package.mkdir(parents=True)
            fixture.OpenCHSHttpContractTests().make_package(package)
            manifest = json.loads((package / 'manifest.json').read_text())
            manifest['package_revision'] = 'test-rehearsal.' + version
            rule = json.loads((package / 'rules.jsonl').read_text())
            rule['action']['target'] = 'SYNTHETIC-DIP-' + version
            (package / 'rules.jsonl').write_text(json.dumps(rule) + '\n')
            (package / 'manifest.json').write_text(json.dumps(manifest))
            manifest['artifact_hash'] = artifact_hash(package)
            (package / 'manifest.json').write_text(json.dumps(manifest))
            manifests[version] = manifest
            port = free_port()
            server = launch([sys.executable, str(ROOT/'scripts/openchs_http.py'), str(package), '--port', str(port)],
                           base_env, folder/'http.log', ROOT)
            processes.append(server)
            endpoint = f'http://127.0.0.1:{port}'
            async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
                for _ in range(100):
                    if server.poll() is not None:
                        raise RuntimeError('HTTP process failed; inspect private rehearsal logs')
                    try:
                        response = await client.get(endpoint + '/healthz')
                        if response.status_code == 200 and response.json()['artifact_hash'] == manifest['artifact_hash']:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise RuntimeError('HTTP readiness timeout')
            config = {'DIP_OPENCHS_URL': endpoint, 'DIP_OPENCHS_PACKAGE_REVISION': manifest['package_revision'],
                      'DIP_OPENCHS_ARTIFACT_HASH': manifest['artifact_hash'],
                      'DIP_SHADOW_OUTBOX_TENANT': tenant, 'DIP_SHADOW_INPUT_STREAM': input_stream,
                      'DIP_SHADOW_OUTBOX_STREAM': output_stream}
            if args.release_routing:
                config['DIP_SHADOW_INPUT_ROUTING'] = 'release_v3'
            for kind in ('diagnosis', 'procedure'):
                config[f'DIP_OPENCHS_{kind.upper()}_SYSTEM'] = manifest['code_dictionary_systems'][kind]
                config[f'DIP_OPENCHS_{kind.upper()}_VERSION'] = manifest['code_dictionary_versions'][kind]
            env, registry, private = signed_worker_env(folder, config)
            revision = 'signed-test-' + version
            registry['registry_revision'] = revision
            save(folder / 'release.json', sign_registry(registry, private, key_id='test-key'))
            del private
            env['DIP_TEST_REGISTRY_REVISION'] = revision
            worker_envs[version] = dict(base_env, **env, DIP_SHADOW_OUTBOX_ENABLED='true',
                DIP_SHADOW_HASH_SALT=salt,
                DIP_SHADOW_OUTBOX_DATABASE_URL=f"postgresql+asyncpg://{role}@127.0.0.1:{state['pg_port']}/postgres",
                NATS_URL=f"nats://127.0.0.1:{state['nats_port']}", NATS_USER='', NATS_PASSWORD='')
            save(folder / 'worker-env.json', worker_envs[version])
            state[version] = {'http_pid': server.pid, 'url': endpoint,
                              'artifact_hash': manifest['artifact_hash'], 'expires_at': registry['expires_at']}

        producers = {v: DIPShadowSubmitter(nc, env) for v, env in worker_envs.items()}
        if args.release_routing:
            await nc.jetstream().update_stream(StreamConfig(name=input_stream,
                subjects=[producer.subject for producer in producers.values()], storage='file'))
        stages = []
        first_event = None
        for index, (name, version) in enumerate((('start_A', 'A'), ('restart_A', 'A'), ('upgrade_B', 'B'), ('rollback_A', 'A')), 1):
            if worker:
                await asyncio.to_thread(stop, worker, crash=(name == 'restart_A'))
            worker = launch([sys.executable, str(service/'worker.py'), 'dip_shadow'], worker_envs[version],
                           args.output/(name+'.log'), service)
            processes.append(worker)
            if name == 'restart_A':
                event = first_event  # Same input after a real process restart.
            else:
                event = producers[version].prepare(
                    request_id=str(uuid4()), encounter_id='SYNTHETIC-TEST-ENCOUNTER',
                    case={'principal_diagnosis': 'A09.0'})
                if first_event is None:
                    first_event = event
            ack = await nc.jetstream().publish(producers[version].subject, json.dumps(event).encode())
            expected_rows = 1 if index <= 2 else index - 1
            for _ in range(200):
                if worker.poll() is not None:
                    raise RuntimeError('Full worker process failed; inspect private rehearsal logs')
                rows = await admin.fetch('SELECT envelope FROM dip_shadow_audit ORDER BY received_at')
                try:
                    info = await nc.jetstream().consumer_info(input_stream, producers[version].route.durable)
                    acknowledged = info.ack_floor.stream_seq >= ack.seq
                except nats.js.errors.NotFoundError:
                    acknowledged = False
                if len(rows) == expected_rows and acknowledged:
                    break
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError('DIP end-to-end delivery timed out')
            data = [json.loads(row['envelope']) for row in rows]
            matches = [row for row in data if row['causation_id'] == event['event_id']]
            assert len(matches) == 1
            payload = matches[0]['payload']
            assert payload['artifact_hash'] == manifests[version]['artifact_hash']
            assert payload['openchs']['group'] == 'SYNTHETIC-DIP-' + version
            assert payload['execution_mode'] == 'research'
            assert await admin.fetchval("SELECT count(*) FROM dip_shadow_outbox WHERE status='delivered'") == expected_rows
            stages.append({'stage': name, 'worker_pid': worker.pid, 'input_ack_seq': info.ack_floor.stream_seq,
                           'audit_rows': len(rows), 'group': payload['openchs']['group'],
                           'artifact_hash': payload['artifact_hash']})
            # Earlier records must remain byte-for-byte unchanged after upgrade/rollback.
            if index == 1:
                first_audit = data[0]
            assert data[0] == first_audit
        if args.release_routing:
            from dip_routing_rehearsal import exercise_routing
            worker, routed_stages = await exercise_routing(
                args=args, state=state, processes=processes, launch=launch, stop=stop,
                worker=worker, service=service, producers=producers, admin=admin, nc=nc,
                input_stream=input_stream, history=data)
            stages.extend(routed_stages)
        else:
            # Queue an A-bound input while stopped, then deliberately start B.
            # B must NAK, with no grouping output; rollback A must consume the backlog.
            await asyncio.to_thread(stop, worker)
            producer = DIPShadowSubmitter(nc, worker_envs['A'])
            queued = producer.prepare(request_id=str(uuid4()), encounter_id='SYNTHETIC-BACKLOG',
                                      case={'principal_diagnosis': 'A09.0'})
            receipt = await producer.publish(queued)
            worker = launch([sys.executable, str(service/'worker.py'), 'dip_shadow'], worker_envs['B'],
                            args.output/'backlog_B.log', service)
            processes.append(worker)
            for _ in range(200):
                if worker.poll() is not None:
                    raise RuntimeError('Backlog B worker exited')
                info = await nc.jetstream().consumer_info(input_stream, 'dip-shadow-input')
                if info.num_redelivered >= 1:
                    break
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError('Wrong-release backlog was not retried')
            assert info.ack_floor.stream_seq == 4 and info.num_ack_pending == 1
            assert await admin.fetchval('SELECT count(*) FROM dip_shadow_outbox') == 3
            assert await admin.fetchval('SELECT count(*) FROM dip_shadow_audit') == 3
            stages.append({'stage': 'backlog_A_rejected_by_B', 'input_ack_seq': 4,
                           'audit_rows': 3, 'pending': 1, 'redelivered': info.num_redelivered})
            await asyncio.to_thread(stop, worker)
            worker = launch([sys.executable, str(service/'worker.py'), 'dip_shadow'], worker_envs['A'],
                            args.output/'backlog_recovery_A.log', service)
            processes.append(worker)
            for _ in range(200):
                if worker.poll() is not None:
                    raise RuntimeError('Backlog A worker exited')
                info = await nc.jetstream().consumer_info(input_stream, 'dip-shadow-input')
                rows = await admin.fetch('SELECT envelope FROM dip_shadow_audit ORDER BY received_at')
                if info.ack_floor.stream_seq >= receipt['sequence'] and len(rows) == 4:
                    break
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError('Rollback did not recover release-bound backlog')
            recovered = [json.loads(row['envelope']) for row in rows]
            assert recovered[:3] == data
            result = recovered[-1]
            assert result['causation_id'] == queued['event_id']
            assert result['payload']['artifact_hash'] == manifests['A']['artifact_hash']
            assert result['payload']['openchs']['group'] == 'SYNTHETIC-DIP-A'
            stages.append({'stage': 'backlog_recovered_by_A', 'input_ack_seq': info.ack_floor.stream_seq,
                           'audit_rows': 4, 'group': result['payload']['openchs']['group']})
        state.update(worker_pid=worker.pid, tenant=tenant, active_version='A', role=role)
        save(args.output/'deployment.json', state)
        report = {'environment': 'test', 'production_ready': False, 'independent_golden_cases': 0,
                  'container_processes': args.container_processes, 'release_routing': args.release_routing,
                  'completed_at': datetime.now(timezone.utc).isoformat(), 'full_worker_process': True,
                  'stages': stages, 'history_unchanged': True, 'retained': args.keep,
                  'limitations': ['Synthetic packages only', 'No OTLP collector verification',
                                  'Localhost test database uses trust authentication',
                                  'No reboot supervisor; test signature expires after one hour',
                                  'Each release requires an explicitly configured worker; same-release invalid inputs still retry',
                                  'Business source mapping and authorization remain caller responsibilities']}
        save(args.output/'report.json', report)
        print(json.dumps({'report': str(args.output/'report.json'), 'stages_passed': len(stages),
                          'retained': args.keep}), flush=True)
    finally:
        await nc.close()
        await admin.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unicare', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--deps', action='append', default=[])
    parser.add_argument('--keep', action='store_true')
    parser.add_argument('--container-processes', action='store_true')
    parser.add_argument('--release-routing', action='store_true', help='Enable signed v3 release-specific routes')
    parser.add_argument('--image', default='unicare/data-api:latest')
    args = parser.parse_args()
    args.unicare, args.output = args.unicare.resolve(), args.output.resolve()
    if args.keep and not args.container_processes:
        parser.error('--keep requires --container-processes for daemon-managed lifetime')
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for path in args.deps:
        sys.path.insert(0, path)
    tag = uuid4().hex[:12]
    state = {'containers': [], 'test_only': True}
    if args.container_processes:
        state['image_id'] = docker('image', 'inspect', '--format', '{{.Id}}', args.image)
    processes = []
    succeeded = False
    try:
        for name, image, port, extra in (
            ('pg', 'postgres:16-alpine', '5432', ['-e', 'POSTGRES_HOST_AUTH_METHOD=trust']),
            ('nats', 'nats:2.10-alpine', '4222', []),
        ):
            container = 'dip-rehearsal-' + name + '-' + tag
            docker('run', '-d', '--rm', '--name', container,
                   '--label', 'openchs.test_rehearsal=' + str(args.output), *extra, '-p', f'127.0.0.1::{port}',
                   image, *(['-js'] if name == 'nats' else []))
            state['containers'].append(container)
            ports = json.loads(docker('inspect', '--format', '{{json .NetworkSettings.Ports}}', container))
            state[name+'_port'] = int(ports[port+'/tcp'][0]['HostPort'])
        save(args.output/'deployment.json', state)
        for _ in range(60):
            if subprocess.run(['docker','exec',state['containers'][0],'pg_isready','-U','postgres'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError('PostgreSQL readiness timeout')
        asyncio.run(exercise(args, state, processes))
        succeeded = True
    finally:
        if not args.keep or not succeeded:
            for process in reversed(processes):
                stop(process)
            for name in state.get('process_containers', []):
                subprocess.run(['docker', 'rm', name], stdout=subprocess.DEVNULL, check=False)
            for container in reversed(state['containers']):
                subprocess.run(['docker', 'stop', '-t', '3', container], stdout=subprocess.DEVNULL, check=False)
            state['stopped'] = True
            save(args.output/'deployment.json', state)


if __name__ == '__main__':
    main()
