"""Start an authenticated loopback-only Jenkins for NHSA test acceptance.

The operator prepares clean pinned source checkouts and a private password file.
No production credentials or host Git SSH keys are mounted into Jenkins.
"""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess

HERE = Path(__file__).resolve().parent


def start(args):
    root = args.runtime.resolve()
    password = root/'admin-password'
    if not password.is_file() or stat.S_IMODE(password.stat().st_mode) != 0o600:
        raise ValueError('Require a private mode-0600 admin-password file')
    if not 1024 <= args.port <= 65535:
        raise ValueError('Unprivileged loopback port required')
    lock = json.loads((root/'source-lock.json').read_text())
    for name, sha in lock.items():
        repo = root/'sources'/('unicare/shared/'+name if name in ('sdk', 'contracts') else name)
        got = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
        dirty = subprocess.check_output(['git', '-C', str(repo), 'status', '--porcelain'])
        if got != sha or dirty:
            raise ValueError('Source checkout differs from pinned clean commit')
    for directory in ('home', 'runs'):
        (root/directory).mkdir(mode=0o700, exist_ok=True)
    def docker(*argv):
        return subprocess.check_output(['docker', *map(str, argv)], text=True).strip()
    image = docker('image', 'inspect', '--format', '{{.Id}}', args.jenkins_image)
    data_image = docker('image', 'inspect', '--format', '{{.Id}}', args.data_image)
    socket_group = Path('/var/run/docker.sock').stat().st_gid
    command = ['run', '-d', '--name', args.name, '--restart', 'unless-stopped',
        '--network', 'host', '--user', f'{os.getuid()}:{os.getgid()}',
        '--group-add', str(socket_group), '--label', 'openchs.nhsa_ci='+str(root),
        '-e', 'JAVA_OPTS=-Djenkins.install.runSetupWizard=false -Xmx768m',
        '-e', 'JENKINS_OPTS=--httpListenAddress=127.0.0.1 --httpPort='+str(args.port),
        '-e', 'NHSA_SOURCE_ROOT='+str(root/'sources'), '-e', 'NHSA_RUN_ROOT='+str(root/'runs'),
        '-e', 'NHSA_PYTHON='+str(args.python.resolve()), '-e', 'NHSA_DEPS='+str(args.deps.resolve()),
        '-e', 'NHSA_DATA_IMAGE='+data_image]
    for source, destination, mode in (
        (root/'home', Path('/var/jenkins_home'), 'rw'),
        (root/'sources', root/'sources', 'ro'), (root/'runs', root/'runs', 'rw'),
        (password, Path('/run/nhsa-admin-password'), 'ro'),
        (HERE/'init.groovy', Path('/var/jenkins_home/init.groovy.d/nhsa.groovy'), 'ro'),
        (HERE/'build.sh', Path('/run/nhsa-build.sh'), 'ro'),
        (args.python_root.resolve(), args.python_root.resolve(), 'ro'),
        (args.deps.resolve(), args.deps.resolve(), 'ro'),
        (Path('/usr/bin/docker'), Path('/usr/bin/docker'), 'ro'),
        (Path('/var/run/docker.sock'), Path('/var/run/docker.sock'), 'rw'),
    ):
        command.extend(['-v', f'{source}:{destination}:{mode}'])
    container = docker(*command, image)
    state = dict(container=container, name=args.name, url=f'http://127.0.0.1:{args.port}',
        job='nhsa-test-acceptance', jenkins_image=image, data_image=data_image,
        environment='test', production_ready=False, source_lock=lock)
    (root/'service.json').write_text(json.dumps(state, indent=2)+'\n')
    print(json.dumps({'status': 'started', 'url': state['url'], 'job': state['job']}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--python', type=Path, required=True)
    parser.add_argument('--python-root', type=Path, required=True)
    parser.add_argument('--deps', type=Path, required=True)
    parser.add_argument('--data-image', required=True)
    parser.add_argument('--jenkins-image', default='jenkins/jenkins:lts-jdk21')
    parser.add_argument('--port', type=int, default=18089)
    parser.add_argument('--name', default='openchs-nhsa-jenkins')
    start(parser.parse_args())
