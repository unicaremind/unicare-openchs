import json
from pathlib import Path
import unittest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]


def load_schema(name):
    return json.loads((ROOT / 'schemas' / name).read_text())


class UniCareOSContractTests(unittest.TestCase):
    def test_openchs_request_and_result_contracts_validate(self):
        request = {
            'system': 'DRG', 'package_revision': 'synthetic-1', 'artifact_hash': 'a' * 64,
            'dictionary_systems': {'diagnosis': 'synthetic-diagnosis', 'procedure': 'synthetic-procedure'},
            'dictionary_versions': {'diagnosis': 'synthetic-1', 'procedure': 'synthetic-1'},
            'case': {'principal_diagnosis': 'SYN-ROOT'}, 'mode': 'research'}
        result = {
            'ok': True, 'system': 'DRG', 'status': 'grouped', 'group': 'SYN-001',
            'candidates': ['SYN-001'], 'reason_codes': [], 'missing_paths': [], 'trace': [],
            'trace_truncated': False, 'execution_mode': 'research',
            'package_revision': 'synthetic-1', 'artifact_hash': 'a' * 64,
            'backend': 'openchs'}
        for schema, value in [('unicare-grouper-api.schema.json', request),
                               ('unicare-grouper-result.schema.json', result)]:
            errors = list(Draft202012Validator(load_schema(schema)).iter_errors(value))
            self.assertEqual(errors, [], schema)

    def test_shadow_diff_forbids_plaintext_identity_shape(self):
        diff = {
            'tenant_id_hash': 'b' * 64, 'encounter_id_hash': 'c' * 64, 'system': 'DRG',
            'opendrg': {'group': 'ES19'}, 'openchs': {'group': 'SYN-001'},
            'changed_fields': ['group'], 'package_revision': 'synthetic-1',
            'artifact_hash': 'a' * 64, 'decision': 'shadow_only'}
        errors = list(Draft202012Validator(load_schema('unicare-shadow-diff.schema.json')).iter_errors(diff))
        self.assertEqual(errors, [])
        self.assertNotIn('tenant_id', diff)
        self.assertNotIn('encounter_id', diff)
