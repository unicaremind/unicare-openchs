import copy
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from case_adapter import adapt_case
from dip_compiler import compile_early
from load_package import group_package
from artifact_hash import artifact_hash
from runtime import evaluate, UNKNOWN
from jsonschema import Draft202012Validator

CASE = {'principal_diagnosis': 'synthetic-diagnosis',
        'diagnosis_code_system': 'synthetic', 'diagnosis_code_system_version': 'test',
        'procedure_code_system': 'synthetic', 'procedure_code_system_version': 'test'}


class CaseAdapterTests(unittest.TestCase):
    def test_code_fields_reject_trailing_newline_without_normalizing(self):
        # Regex '$' alone can match before a final newline. Every code field
        # must consume the entire string before dictionary/list matching.
        for field in ('principal_diagnosis','secondary_diagnoses',
                      'principal_procedure','secondary_procedures'):
            for suffix in ('\n','\r\n','\u2028','\u3000'):
                with self.subTest(field=field,suffix=suffix):
                    value='synthetic-code'+suffix
                    case=dict(CASE,**{field:[value] if field.startswith('secondary_') else value})
                    original=copy.deepcopy(case)
                    with self.assertRaisesRegex(ValueError,'invalid MedicalCase'):
                        adapt_case(case)
                    self.assertEqual(case,original)

    def test_explicit_partial_diagnoses_preserve_members_and_unknown(self):
        case = dict(CASE, secondary_diagnoses=['known', 'known'], diagnoses_complete=False)
        original = copy.deepcopy(case)
        facts = adapt_case(case)
        self.assertEqual(case, original)
        self.assertEqual(facts['all_diagnoses'], ['synthetic-diagnosis', 'known', 'known'])
        self.assertFalse(facts['secondary_diagnoses_complete'])
        self.assertFalse(facts['all_diagnoses_complete'])
        for field in ('secondary_diagnoses', 'all_diagnoses'):
            predicate = {'op': 'any_in_set', 'field': field, 'set': 'target'}
            self.assertIs(evaluate(predicate, facts, {'target': {'known'}}), True)
            self.assertEqual(evaluate(predicate, facts, {'target': {'absent'}}), UNKNOWN)
            self.assertEqual(evaluate({'op': 'not', 'arg': predicate}, facts, {'target': {'absent'}}), UNKNOWN)
            self.assertEqual(facts['_missing_paths'][field], ['/case/diagnoses_complete'])

    def test_diagnosis_completeness_contract_and_legacy_inputs(self):
        for diagnoses in ([], ['known']):
            for flag in (True, False):
                self.assertIs(adapt_case(dict(CASE, secondary_diagnoses=diagnoses,
                                             diagnoses_complete=flag))['all_diagnoses_complete'], flag)
            self.assertTrue(adapt_case(dict(CASE, secondary_diagnoses=diagnoses))['all_diagnoses_complete'])
        self.assertFalse(adapt_case(CASE)['all_diagnoses_complete'])
        self.assertFalse(adapt_case(dict(CASE, secondary_diagnoses=None))['all_diagnoses_complete'])
        for case in (dict(CASE, diagnoses_complete=True),
                     dict(CASE, diagnoses_complete=True, secondary_diagnoses=None),
                     *(dict(CASE, diagnoses_complete=value) for value in (None, 'false', 0, 1))):
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, 'invalid MedicalCase'):
                adapt_case(case)

    def test_secondary_code_limit_preserves_duplicates_and_rejects_before_schema(self):
        for field in ('secondary_diagnoses', 'secondary_procedures'):
            with self.subTest(field=field), patch('request_io.MAX_SECONDARY_CODES', 2):
                facts = adapt_case(dict(CASE, **{field: ['X', 'X']}))
                self.assertEqual(facts[field], ['X', 'X'])
                with patch('case_adapter.VALIDATOR') as validator, patch(
                        'case_adapter.copy.deepcopy', side_effect=AssertionError('must not copy')):
                    validator.iter_errors.side_effect = AssertionError('must not validate')
                    with self.assertRaisesRegex(ValueError, 'resource limit exceeded: '+field):
                        adapt_case(dict(CASE, **{field: ['X']*3}))

    def test_extension_depth_and_cycles_checked_before_schema_and_copy(self):
        payload = 'x'
        for _ in range(30):
            payload = [payload]
        adapt_case(dict(CASE, extensions={'synthetic.payload': payload}))
        cycle = []; cycle.append(cycle)
        for value, message in [([payload], 'resource limit exceeded: depth'), (cycle, 'contains a cycle')]:
            with self.subTest(message=message), patch('case_adapter.VALIDATOR') as validator, patch(
                    'case_adapter.copy.deepcopy', side_effect=AssertionError('must not copy')):
                validator.iter_errors.side_effect = AssertionError('must not validate')
                with self.assertRaisesRegex(ValueError, message):
                    adapt_case(dict(CASE, extensions={'synthetic.payload': value}))

    def test_preserves_order_duplicates_sources_and_input(self):
        case = dict(CASE, principal_procedure='P', secondary_procedures=['Q', 'P'])
        before = copy.deepcopy(case)
        facts = adapt_case(case)
        self.assertEqual(facts['all_procedures'], ['P', 'Q', 'P'])
        self.assertEqual(facts['_view_sources']['all_procedures'], [
            '/case/principal_procedure', '/case/secondary_procedures/0', '/case/secondary_procedures/1'])
        self.assertFalse(facts['all_procedures_complete'])
        facts['secondary_procedures'].append('R')
        self.assertEqual(case, before)

    def test_external_views_and_invalid_completeness_are_rejected(self):
        for values in ({'all_procedures': ['P']}, {'procedures_complete': True},
                       {'procedures_complete': True, 'principal_procedure': None, 'secondary_procedures': None},
                       {'secondary_procedures': 'P'}, {'_missing_paths': {}}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                adapt_case(dict(CASE, **values))

    def test_known_absence_differs_from_missing_procedure(self):
        predicate = {'op': 'in_set', 'field': 'principal_procedure', 'set': 'operations'}
        absent = adapt_case(dict(CASE, principal_procedure=None, secondary_procedures=[], procedures_complete=True))
        self.assertIs(evaluate(predicate, absent, {'operations': {'P'}}), False)
        self.assertEqual(evaluate(predicate, adapt_case(CASE), {'operations': {'P'}}), UNKNOWN)

    def test_official_joint_rule_through_package_with_external_case(self):
        rows = []
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            for line in stream:
                row = json.loads(line)
                if row['source']['sheet'] == '一、先期分组' and row['source']['row'] in (16, 17):
                    rows.append(compile_early(row))
        self.assertEqual(len(rows), 2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            profile = {'profile_id': 'test-early', 'system': 'DIP', 'version': '3.0',
                       'dictionary_match': 'exact', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                       'default_rule_policy': 'explicit_last', 'entry_policy': 'profile_defined',
                       'procedure_views': ['original'], 'phases': ['early'], 'coverage_edges': [],
                       'fact_providers': [], 'evidence': ['source-expression-test'], 'status': 'draft'}
            (path/'semantic-profile.json').write_text(json.dumps(profile))
            (path/'rules.jsonl').write_text(''.join(json.dumps(r['ir'])+'\n' for r in rows))
            manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
            manifest['semantic_profile'] = profile['profile_id']
            manifest['code_dictionary_versions'] = {'diagnosis': 'test', 'procedure': 'test'}
            manifest['code_dictionary_systems'] = {'diagnosis': 'synthetic', 'procedure': 'synthetic'}
            (path/'manifest.json').write_text(json.dumps(manifest))
            sets = {k: v for r in rows for k, v in r['sets'].items()}
            (path/'sets.json').write_text(json.dumps(sets))
            manifest['artifact_hash'] = artifact_hash(path)
            (path/'manifest.json').write_text(json.dumps(manifest))
            validator = Draft202012Validator(json.loads((ROOT/'schemas/group-result.schema.json').read_text()))
            scenarios = [(['96.7201', '39.9500x007'], True, 'ambiguous'),
                         (['96.7201', '39.9500x007'], False, 'ambiguous'),
                         (['96.7201'], True, 'grouped'),
                         (['96.7201'], False, 'insufficient_data'),
                         ([], True, 'ungrouped'), ([], False, 'insufficient_data')]
            for operations, complete, status in scenarios:
                with self.subTest(operations=operations, complete=complete):
                    case = dict(CASE, principal_procedure=None, secondary_procedures=operations,
                                procedures_complete=complete)
                    result = group_package(path, case, sets, mode='research')
                    validator.validate(result)
                    self.assertEqual(result['status'], status)
                    self.assertTrue(all(e['phase'] == 'early' for e in result['trace']))
                    if status == 'insufficient_data':
                        self.assertIn('/case/procedures_complete', result['details']['missing_paths'])
                        self.assertNotIn('/case/all_procedures', result['details']['missing_paths'])
            # Synthetic policy over real source predicates, not approval of official precedence.
            joint = next(row['ir']['id'] for row in rows if row['interpretation']['procedure'] == 'all_codes_required')
            single = next(row['ir']['id'] for row in rows if row['ir']['id'] != joint)
            profile['coverage_edges'] = [{'from': 'rule:' + joint, 'to': 'rule:' + single,
                                          'relation': 'dominates', 'condition': None}]
            (path/'semantic-profile.json').write_text(json.dumps(profile))
            manifest['artifact_hash'] = artifact_hash(path)
            (path/'manifest.json').write_text(json.dumps(manifest))
            case = dict(CASE, principal_procedure=None, secondary_procedures=['96.7201', '39.9500x007'],
                        procedures_complete=False)
            result = group_package(path, case, mode='research')
            self.assertEqual(result['details']['candidate_resolution']['winner_rule_ids'], [joint])
            self.assertEqual(result['status'], 'grouped')
            validator.validate(result)
            case['secondary_procedures'] = ['96.7201']
            self.assertEqual(group_package(path, case, mode='research')['status'], 'insufficient_data')
            case['procedures_complete'] = True
            self.assertEqual(group_package(path, case, mode='research')['details']['candidate_resolution']['winner_rule_ids'], [single])
