"""Trigger a real Jenkins build and verify archived NHSA acceptance evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import time

import httpx


def run(root):
    service = json.loads((root/'service.json').read_text())
    base = service['url']
    password = (root/'admin-password').read_text().strip()
    with httpx.Client(base_url=base, auth=('nhsa-admin', password), trust_env=False, timeout=30) as client:
        for _ in range(90):
            try:
                ready = client.get('/api/json')
                if ready.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(2)
        else:
            raise RuntimeError('Jenkins authenticated readiness failed')
        with httpx.Client(base_url=base, trust_env=False) as anonymous:
            assert anonymous.get('/api/json').status_code in (401, 403)
        crumb = client.get('/crumbIssuer/api/json')
        crumb.raise_for_status()
        headers = {crumb.json()['crumbRequestField']: crumb.json()['crumb']}
        response = client.post('/job/'+service['job']+'/build', headers=headers)
        assert response.status_code == 201, response.status_code
        queue = response.headers['location']
        for _ in range(90):
            value = client.get(queue+'api/json').json()
            if value.get('cancelled'):
                raise RuntimeError('Build cancelled')
            if value.get('executable'):
                build = value['executable']
                break
            time.sleep(1)
        else:
            raise RuntimeError('Build did not leave queue')
        print(json.dumps({'status': 'building', 'build_number': build['number'], 'url': build['url']}), flush=True)
        for _ in range(600):
            response = client.get(build['url']+'api/json')
            response.raise_for_status()
            info = response.json()
            if not info['building']:
                break
            time.sleep(2)
        else:
            raise RuntimeError('Build timeout')
        report = {'environment': 'test', 'production_ready': False, 'jenkins_build_number': build['number'],
                  'jenkins_result': info['result'], 'build_url': build['url'],
                  'anonymous_access_denied': True, 'gitee_webhook_enabled': False,
                  'source_lock': service['source_lock']}
        if info['result'] != 'SUCCESS':
            (root/f'build-{build["number"]}-console.log').write_text(client.get(build['url']+'consoleText').text)
            (root/'jenkins-build-report.json').write_text(json.dumps(report, indent=2)+'\n')
            raise RuntimeError('Jenkins build failed; private console saved')
        artifact = client.get(build['url']+'artifact/ci-summary.json')
        artifact.raise_for_status()
        summary = artifact.json()
        assert summary['status'] == 'passed' and summary['cleanup'] == 'passed'
        assert summary['production_ready'] is False and summary['unit']['skipped'] == 0
        for name, identity in summary['checkouts'].items():
            assert identity['head'] == service['source_lock'][name] and identity['dirty'] is False
        assert len(summary['acceptance']['scenarios']) == 4
        report.update(status='passed', self_hosted_ci_verified=True,
                      artifact_sha256=hashlib.sha256(artifact.content).hexdigest(),
                      unit_tests=summary['unit']['tests_run'], scenarios=summary['acceptance']['scenarios'],
                      cleanup='passed')
        (root/'jenkins-build-report.json').write_text(json.dumps(report, indent=2)+'\n')
        print(json.dumps({'status': 'passed', 'build_number': build['number'],
                          'unit_tests': report['unit_tests'], 'report': str(root/'jenkins-build-report.json')}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True)
    run(parser.parse_args().runtime.resolve())
