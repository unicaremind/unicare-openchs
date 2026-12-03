"""Opt-in real loopback HTTP + SDK test using pinned XLSX-derived research rules.

No production database writes or independent clinical expectations are implied.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from jsonschema import Draft202012Validator
from openchs_http import OpenCHSService, make_handler
from load_package import _group_loaded

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT') and os.getenv('OPENCHS_LOOPBACK_TEST') == '1',
                     'requires explicit SDK checkout and loopback test opt-in')
class WorkbookHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_workbook_to_socket_to_sdk(self):
        sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        with patch.object(sys, 'path', [str(sdk), str(sdk.parents[1]), *sys.path]):
            from unicare_sdk.data.semantics.knowledge_graph.drg_graph.openchs.http_backend import OpenCHSBackend
            from unicare_sdk.data.semantics.knowledge_graph.drg_graph.grouper import DRGGroupingInput
        spec = importlib.util.spec_from_file_location('workbook_http_builder', ROOT/'tools/opendrg-analysis/mdce.py')
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        rows = [json.loads(line) for line in (ROOT/'docs/rule-analysis/audit/rows.jsonl').open()]
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)/'package'
            builder.build(rows, package, full=True)
            service = OpenCHSService(package, registered_fact_providers=['drg.cc_mcc'])
            self.assertFalse(service.manifest['production_ready'])
            self.assertEqual(service.manifest['source_sha256'], [builder.SOURCE_HASH])
            server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(service))
            server.daemon_threads = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                manifest = service.manifest
                env = {'UNICARE_OPENCHS_MODE': 'research',
                       'UNICARE_OPENCHS_URL': f'http://127.0.0.1:{server.server_port}',
                       'UNICARE_OPENCHS_TIMEOUT': '10',
                       'UNICARE_OPENCHS_PACKAGE_REVISION': manifest['package_revision'],
                       'UNICARE_OPENCHS_ARTIFACT_HASH': manifest['artifact_hash']}
                for name in ('diagnosis', 'procedure'):
                    env[f'UNICARE_OPENCHS_{name.upper()}_SYSTEM'] = manifest['code_dictionary_systems'][name]
                    env[f'UNICARE_OPENCHS_{name.upper()}_VERSION'] = manifest['code_dictionary_versions'][name]
                with patch.dict(os.environ, env):
                    backend = OpenCHSBackend()
                    inp = DRGGroupingInput(tenant_id='synthetic-tenant', patient_age=45,
                                           patient_sex='M', main_diagnosis_icd10='J18.900',
                                           secondary_diagnoses=[], procedures=[])
                    payload = backend._payload(inp)
                    direct = _group_loaded(service.loaded, payload['case'], mode='research', trace_limit=0)
                    self.assertEqual(direct['status'], 'grouped')
                    import httpx
                    async with httpx.AsyncClient(trust_env=False) as client:
                        response = await client.post(env['UNICARE_OPENCHS_URL']+'/v1/drg/group', json=payload)
                        response.raise_for_status()
                        body = response.json()
                        Draft202012Validator(json.loads((ROOT/'schemas/unicare-grouper-result.schema.json').read_text())).validate(body)
                        self.assertEqual(body['group'], direct['group'])
                        self.assertEqual(body['hierarchy'], {k:direct['details'][k] for k in ('mdc','adrg')})
                        payload['mode'] = 'production'
                        rejected = await client.post(env['UNICARE_OPENCHS_URL']+'/v1/drg/group', json=payload)
                        self.assertEqual(rejected.status_code, 409)
                    # Real SDK network request: no MockTransport and no patched client.
                    with patch.dict(os.environ, {'NO_PROXY': '127.0.0.1', 'no_proxy': '127.0.0.1'}):
                        result = await backend.group(inp)
                    self.assertTrue(result.is_valid)
                    self.assertEqual(result.drg_code, direct['group'])
                    self.assertEqual(result.mdc_code, direct['details']['mdc'])
                    self.assertEqual(result.adrg_code, direct['details']['adrg'])
                    self.assertEqual(result.raw_result['hierarchy'], body['hierarchy'])
                    self.assertEqual(result.raw_result['artifact_hash'], manifest['artifact_hash'])
                    self.assertEqual(result.raw_result['execution_mode'], 'research')
                    if os.getenv('OPENCHS_SHADOW_PERSISTENCE_TEST') == '1':
                        from workbook_shadow_support import verify_shadow_persistence
                        with patch.dict(os.environ, {'NO_PROXY': '127.0.0.1', 'no_proxy': '127.0.0.1'}):
                            await verify_shadow_persistence(
                                self, backend, inp, result, sdk,
                                os.environ['DRG_SHADOW_TEST_DATABASE_URL'],
                                os.environ['DRG_SHADOW_TEST_NATS_URL'])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
