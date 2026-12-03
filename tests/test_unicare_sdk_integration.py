"""Optional cross-repository contract regression using an explicit SDK checkout.

Run with UNICARE_SDK_ROOT=/path/to/unicare-os/shared/sdk. Synthetic rules prove
transport-contract compatibility only; they are not independent golden cases.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artifact_hash import artifact_hash
from openchs_http import OpenCHSService, RequestError

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT'), 'requires explicit SDK checkout')
class UniCareSDKIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sdk_root = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        self.path_patch = patch.object(sys, 'path', [str(sdk_root), str(sdk_root.parents[1]), *sys.path])
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        p = Path(self.directory.name)
        profile = {
            'profile_id': 'synthetic.drg', 'system': 'DRG', 'version': '0.1',
            'dictionary_match': 'exact', 'count_mode': 'unique_codes',
            'unknown_policy': 'block', 'default_rule_policy': 'explicit_last',
            'entry_policy': 'ordered_first_match', 'procedure_views': ['original'],
            'phases': ['mdc', 'adrg', 'drg'], 'coverage_edges': [],
            'fact_providers': ['drg.cc_mcc'], 'evidence': ['synthetic'], 'status': 'draft',
        }
        (p / 'semantic-profile.json').write_text(json.dumps(profile))
        rule = json.loads((ROOT / 'tests/fixtures/synthetic-ir.json').read_text())
        root = dict(rule, id='root', phase='mdc', parent=None,
                    when={'op': 'literal', 'value': True},
                    action={'type': 'candidate', 'target': 'synthetic-mdc'})
        terminal = dict(rule, id='terminal', phase='drg', parent='synthetic-group',
                        when={'op': 'literal', 'value': True},
                        action={'type': 'candidate', 'target': 'synthetic-terminal'})
        (p / 'sets.json').write_text(json.dumps({'synthetic-operations': ['P']}))
        (p / 'rules.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in [root, rule, terminal]))
        (p / 'drg-execution-plan.json').write_text(json.dumps({
            'selection': 'ordered_first_match', 'no_adrg_match': 'stop',
            'default_drg_rule_ids': ['terminal'],
        }))
        manifest = json.loads((ROOT / 'tests/fixtures/draft-package.json').read_text())
        manifest.update(system='DRG', rule_version='0.1', semantic_profile='synthetic.drg',
                        code_dictionary_systems={'diagnosis': 'synthetic', 'procedure': 'synthetic'},
                        code_dictionary_versions={'diagnosis': 'test', 'procedure': 'test'})
        (p / 'manifest.json').write_text(json.dumps(manifest))
        manifest['artifact_hash'] = artifact_hash(p)
        (p / 'manifest.json').write_text(json.dumps(manifest))
        self.service = OpenCHSService(p, registered_fact_providers=['drg.cc_mcc'])
        self.env_patch = patch.dict(os.environ, {
            'UNICARE_OPENCHS_MODE': 'research',
            'UNICARE_OPENCHS_URL': 'http://synthetic-openchs',
            'UNICARE_OPENCHS_TIMEOUT': '10',
            'UNICARE_OPENCHS_PACKAGE_REVISION': manifest['package_revision'],
            'UNICARE_OPENCHS_ARTIFACT_HASH': manifest['artifact_hash'],
            'UNICARE_OPENCHS_DIAGNOSIS_SYSTEM': 'synthetic',
            'UNICARE_OPENCHS_PROCEDURE_SYSTEM': 'synthetic',
            'UNICARE_OPENCHS_DIAGNOSIS_VERSION': 'test',
            'UNICARE_OPENCHS_PROCEDURE_VERSION': 'test',
        })
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def input(self, **kwargs):
        from unicare_sdk.data.semantics.knowledge_graph.drg_graph.grouper import DRGGroupingInput
        return DRGGroupingInput(tenant_id='synthetic-tenant', patient_age=40,
                                patient_sex='M', main_diagnosis_icd10='A09.0',
                                procedures=['P'], **kwargs)

    async def test_sdk_roundtrip_through_real_schema_and_drg_execution(self):
        import httpx
        from unicare_sdk.data.semantics.knowledge_graph.drg_graph.openchs.http_backend import OpenCHSBackend

        def handler(request):
            self.assertEqual(request.url.path, '/v1/drg/group')
            result = self.service.handle(json.loads(request.content), route_system='DRG')
            return httpx.Response(200, json=result)

        original = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        with patch.object(httpx, 'AsyncClient', lambda **kw: original(transport=transport, **kw)):
            for extra in ({}, {'openchs_discharge_status': {
                    'code': '1', 'system': 'synthetic-discharge', 'version': 'test'}}):
                with self.subTest(extra=extra):
                    result = await OpenCHSBackend().group(self.input(extra=extra))
                    self.assertEqual(result.raw_status, 'grouped')
                    self.assertEqual(result.drg_code, 'synthetic-terminal')
                    self.assertEqual(result.mdc_code, 'synthetic-mdc')
                    self.assertEqual(result.adrg_code, 'synthetic-group')

    async def test_unbound_legacy_status_reproduces_original_schema_failure(self):
        from unicare_sdk.data.semantics.knowledge_graph.drg_graph.openchs.http_backend import OpenCHSBackend
        request = OpenCHSBackend()._payload(self.input())
        request['case']['discharge_status'] = 'home'
        self.assertEqual(self.service.handle(request)['status'], 'invalid_input')

    async def test_synthetic_package_remains_rejected_in_production(self):
        from unicare_sdk.data.semantics.knowledge_graph.drg_graph.openchs.http_backend import OpenCHSBackend
        request = OpenCHSBackend()._payload(self.input())
        request.update(mode='production', context={
            'region': 'CN', 'care_setting': 'inpatient', 'reference_date': '2026-09-19'})
        with self.assertRaises(RequestError):
            self.service.handle(request)
