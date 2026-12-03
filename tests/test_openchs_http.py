import json
import tempfile
import unittest
from io import BytesIO
from unittest.mock import patch
from pathlib import Path

from artifact_hash import artifact_hash
from openchs_http import OpenCHSService, RequestError, make_handler


ROOT = Path(__file__).resolve().parents[1]
CASE = {
    'principal_diagnosis': 'A09.0',
    'diagnosis_code_system': 'synthetic',
    'diagnosis_code_system_version': 'test',
    'procedure_code_system': 'synthetic',
    'procedure_code_system_version': 'test',
}


class OpenCHSHttpContractTests(unittest.TestCase):
    def make_package(self, directory):
        p = Path(directory)
        profile = {
            'profile_id': 'synthetic.dip', 'system': 'DIP', 'version': '3.0',
            'dictionary_match': 'exact', 'count_mode': 'unique_codes',
            'unknown_policy': 'block', 'default_rule_policy': 'explicit_last',
            'entry_policy': 'ordered_first_match', 'procedure_views': ['original'],
            'phases': ['dip'], 'coverage_edges': [], 'fact_providers': [],
            'evidence': ['synthetic'], 'status': 'draft',
        }
        (p / 'semantic-profile.json').write_text(json.dumps(profile), encoding='utf-8')
        rule = json.loads((ROOT / 'tests/fixtures/synthetic-ir.json').read_text())
        rule.update(id='r1', system='DIP', phase='dip', parent=None,
                    when={'op': 'literal', 'value': True})
        (p / 'rules.jsonl').write_text(json.dumps(rule) + '\n', encoding='utf-8')
        manifest = json.loads((ROOT / 'tests/fixtures/draft-package.json').read_text())
        manifest.update({
            'semantic_profile': 'synthetic.dip',
            'code_dictionary_systems': {'diagnosis': 'synthetic', 'procedure': 'synthetic'},
            'code_dictionary_versions': {'diagnosis': 'test', 'procedure': 'test'},
        })
        (p / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        manifest['artifact_hash'] = artifact_hash(p)
        (p / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        return p, manifest

    def request(self, manifest):
        return {
            'system': 'DIP', 'package_revision': manifest['package_revision'],
            'artifact_hash': manifest['artifact_hash'],
            'dictionary_systems': manifest['code_dictionary_systems'],
            'dictionary_versions': manifest['code_dictionary_versions'],
            'case': CASE, 'mode': 'research', 'trace_limit': 10,
        }

    def test_service_binds_package_and_returns_unicare_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            path, manifest = self.make_package(directory)
            service = OpenCHSService(path)
            result = service.handle(self.request(manifest))
            self.assertTrue(result['ok'])
            self.assertEqual(result['backend'], 'openchs')
            self.assertEqual(result['system'], 'DIP')
            self.assertNotIn('hierarchy', result)
            self.assertEqual(result['status'], 'grouped')
            self.assertEqual(result['group'], 'synthetic-group')
            self.assertEqual(result['execution_mode'], 'research')
            self.assertEqual(result['artifact_hash'], manifest['artifact_hash'])

    def test_package_info_is_snapshot_identity_without_mutable_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            path, manifest = self.make_package(directory)
            service = OpenCHSService(path)
            info = service.package_info()
            self.assertEqual(info['version'], manifest['rule_version'])
            self.assertEqual(info['artifact_hash'], manifest['artifact_hash'])
            self.assertEqual(info['dictionary_systems'], manifest['code_dictionary_systems'])
            self.assertFalse(info['production_ready'])
            self.assertFalse(info['production_admitted'])
            self.assertNotIn('package_path', info)
            info['dictionary_systems']['diagnosis'] = 'tampered'
            self.assertEqual(service.package_info()['dictionary_systems']['diagnosis'], 'synthetic')
            self.assertEqual(service.handle(self.request(manifest))['status'], 'grouped')

    def test_http_package_endpoint_returns_no_store_snapshot(self):
        class Connection:
            def __init__(self):
                self.output = BytesIO()

            def makefile(self, *_args):
                return BytesIO(b'GET /v1/package HTTP/1.0\r\n\r\n')

            def sendall(self, data):
                self.output.write(data)

        with tempfile.TemporaryDirectory() as directory:
            path, manifest = self.make_package(directory)
            service = OpenCHSService(path)
            connection = Connection()
            make_handler(service)(connection, ('127.0.0.1', 12345), object())
            headers, raw = connection.output.getvalue().split(b'\r\n\r\n', 1)
            self.assertIn(b'200 OK', headers)
            self.assertIn(b'Cache-Control: no-store', headers)
            self.assertEqual(json.loads(raw)['artifact_hash'], manifest['artifact_hash'])

    def test_service_rejects_identity_mismatch_before_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            path, manifest = self.make_package(directory)
            service = OpenCHSService(path)
            request = self.request(manifest)
            request['artifact_hash'] = '0' * 64
            with self.assertRaisesRegex(RequestError, 'artifact hash') as error:
                service.handle(request)
            self.assertEqual(error.exception.status, 409)

    def test_service_rejects_system_route_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            path, manifest = self.make_package(directory)
            service = OpenCHSService(path)
            with self.assertRaisesRegex(RequestError, 'conflicts with route') as error:
                service.handle(self.request(manifest), route_system='DRG')
            self.assertEqual(error.exception.status, 422)

    def test_case_errors_are_business_results(self):
        with tempfile.TemporaryDirectory() as directory:
            path, manifest = self.make_package(directory)
            service = OpenCHSService(path)
            request = self.request(manifest)
            request['case'] = dict(CASE, diagnosis_code_system='other')
            result = service.handle(request)
            self.assertTrue(result['ok'])
            self.assertEqual(result['status'], 'invalid_input')
            self.assertIsNone(result['group'])

    def test_production_request_requires_independent_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            path, manifest = self.make_package(directory)
            service = OpenCHSService(path)
            request = self.request(manifest)
            request['mode'] = 'production'
            request['context'] = {
                'region': manifest['region'],
                'care_setting': manifest['care_setting'],
                'reference_date': '2026-09-19',
            }
            with patch('openchs_http._group_loaded', side_effect=AssertionError('must not execute')):
                with self.assertRaisesRegex(RequestError, 'not admitted for production') as error:
                    service.handle(request)
            self.assertEqual(error.exception.status, 409)

    def test_admission_uses_executor_snapshot_without_second_directory_read(self):
        from package_io import read_package_files
        with tempfile.TemporaryDirectory() as directory:
            path, manifest = self.make_package(directory)
            with patch('load_package.read_package_files', wraps=read_package_files) as reader:
                service = OpenCHSService(path)
                self.assertEqual(reader.call_count, 1)
            # Replacing evidence on disk cannot authorize the running snapshot.
            (path / 'verification.json').write_text('{"status":"approved"}')
            self.assertIn('detached evidence directory is required', service.production_admission['blockers'])
            self.assertEqual(service.production_admission['artifact_hash'], manifest['artifact_hash'])
            self.assertEqual(service.handle(self.request(manifest))['status'], 'grouped')


if __name__ == '__main__':
    unittest.main()
