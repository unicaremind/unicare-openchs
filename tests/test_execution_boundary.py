"""Behavior checks for the public package and CLI execution boundary."""
import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from load_package import CaseInputError, group_package, load_package
from validate_profile import validate as validate_profile
from validate_package_binding import validate_binding
from package_io import read_package_files
from bounded_json import JSONBudget, MAX_JSON_DEPTH
from request_io import MAX_CASE_FILE_BYTES, MAX_CONTEXT_FILE_BYTES

CASE = {'principal_diagnosis': 'A09.0', 'principal_procedure': 'P',
        'diagnosis_code_system': 'synthetic', 'diagnosis_code_system_version': 'test',
        'procedure_code_system': 'synthetic', 'procedure_code_system_version': 'test'}
CONTEXT = {'region': 'synthetic', 'care_setting': 'synthetic', 'reference_date': '2026-09-14'}


class ExecutionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
        self.manifest.update(semantic_profile='synthetic', region='synthetic', care_setting='synthetic',
                             code_dictionary_versions={'diagnosis': 'test', 'procedure': 'test'},
                             code_dictionary_systems={'diagnosis': 'synthetic', 'procedure': 'synthetic'})
        self.profile = {'profile_id': 'synthetic', 'system': 'DIP', 'version': '3.0',
                        'dictionary_match': 'exact', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                        'default_rule_policy': 'explicit_last', 'entry_policy': 'profile_defined',
                        'procedure_views': ['original'], 'phases': ['early'], 'coverage_edges': [],
                        'fact_providers': [], 'evidence': ['synthetic-only'], 'status': 'draft'}
        rule = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        rule.update(system='DIP', phase='early', parent=None)
        (self.path/'rules.jsonl').write_text(json.dumps(rule)+'\n')
        (self.path/'sets.json').write_text(json.dumps({'synthetic-operations': ['P']}))
        self.rehash()

    def rehash(self):
        (self.path/'semantic-profile.json').write_text(json.dumps(self.profile))
        (self.path/'manifest.json').write_text(json.dumps(self.manifest))
        self.manifest['artifact_hash'] = artifact_hash(self.path)
        (self.path/'manifest.json').write_text(json.dumps(self.manifest))

    def verify_synthetic_fixture(self):
        # Exercises the declared release contract; this is not business certification.
        self.manifest.update(status='verified', production_ready=True, effective_from='2026-09-01',
                             effective_until='2026-09-30', review_evidence=['synthetic-test-only'],
                             code_license='synthetic', rules_license='synthetic')
        self.manifest['gates'] = {key: True for key in self.manifest['gates']}
        self.profile['status'] = 'verified'
        self.rehash()

    def test_default_rejects_draft_and_research_is_explicit(self):
        with self.assertRaisesRegex(ValueError, 'production execution requires'):
            group_package(self.path, CASE)
        result = group_package(self.path, CASE, mode='research')
        self.assertEqual(result['status'], 'grouped')
        self.assertEqual(result['details']['execution_mode'], 'research')
        self.assertFalse(result['details']['production_ready'])
        with self.assertRaisesRegex(ValueError, 'execution mode'):
            group_package(self.path, CASE, mode='reseach')

    def test_exact_match_without_closures_requires_both_dictionary_versions(self):
        self.assertFalse((self.path/'dictionaries.json').exists())
        for mode in ('research', 'production'):
            if mode == 'production':
                self.verify_synthetic_fixture()
            for namespace in ('diagnosis', 'procedure'):
                case = dict(CASE, **{namespace + '_code_system_version': 'wrong-edition'})
                with self.subTest(mode=mode, namespace=namespace):
                    with patch('load_package.group_dip', side_effect=AssertionError('must not execute')):
                        with self.assertRaisesRegex(CaseInputError, 'case dictionary binding mismatch: ' + namespace):
                            group_package(self.path, case, mode=mode, context=CONTEXT)
            self.assertEqual(group_package(self.path, CASE, mode=mode, context=CONTEXT)['status'], 'grouped')

    def test_partial_closure_file_does_not_skip_other_namespace_binding(self):
        (self.path/'dictionaries.json').write_text(json.dumps({
            'diagnosis': {'code_system': 'synthetic', 'version': 'test', 'closures': {}}
        }))
        self.rehash()
        with self.assertRaisesRegex(CaseInputError, 'case dictionary binding mismatch: procedure'):
            group_package(self.path, dict(CASE, procedure_code_system_version='other'), mode='research')

    def test_code_system_identity_is_required_without_closures(self):
        for mode in ('research', 'production'):
            if mode == 'production':
                self.verify_synthetic_fixture()
            for namespace in ('diagnosis', 'procedure'):
                with self.subTest(mode=mode, namespace=namespace):
                    case = dict(CASE, **{namespace + '_code_system': 'other-system'})
                    with patch('load_package.group_dip', side_effect=AssertionError('must not execute')):
                        with self.assertRaisesRegex(CaseInputError, 'case dictionary binding mismatch: ' + namespace):
                            group_package(self.path, case, mode=mode, context=CONTEXT)

    def test_missing_or_malformed_system_declarations_fail_at_load(self):
        original = self.manifest['code_dictionary_systems']
        for value in (None, {}, {'diagnosis': 'synthetic'},
                      dict(original, procedure=' '), dict(original, diagnosis=' synthetic'),
                      dict(original, extra='unsupported')):
            with self.subTest(value=value):
                if value is None:
                    self.manifest.pop('code_dictionary_systems', None)
                else:
                    self.manifest['code_dictionary_systems'] = value
                self.rehash()
                with self.assertRaisesRegex(ValueError, 'invalid manifest'):
                    load_package(self.path)

    def test_closure_identity_must_match_manifest_and_is_hashed(self):
        dictionaries = {'diagnosis': {'code_system': 'other-system', 'version': 'test', 'closures': {}}}
        (self.path/'dictionaries.json').write_text(json.dumps(dictionaries))
        self.rehash()
        with self.assertRaisesRegex(ValueError, 'manifest dictionary code system mismatch: diagnosis'):
            load_package(self.path)
        dictionaries['diagnosis']['code_system'] = 'synthetic'
        (self.path/'dictionaries.json').write_text(json.dumps(dictionaries))
        self.rehash()
        self.assertEqual(group_package(self.path, CASE, mode='research')['status'], 'grouped')
        with self.assertRaisesRegex(CaseInputError, 'case dictionary binding mismatch: procedure'):
            group_package(self.path, dict(CASE, procedure_code_system='other'), mode='research')
        self.manifest['code_dictionary_systems']['procedure'] = 'other'
        (self.path/'manifest.json').write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
            load_package(self.path)
        self.rehash()
        with self.assertRaisesRegex(CaseInputError, 'case dictionary binding mismatch: procedure'):
            group_package(self.path, CASE, mode='research')
        self.assertEqual(group_package(self.path, dict(CASE, procedure_code_system='other'),
                                       mode='research')['status'], 'grouped')

    def test_dictionary_predicates_cannot_cross_namespaces_or_use_numeric_fields(self):
        original = json.loads((self.path/'rules.jsonl').read_text())
        dictionaries = {name: {'code_system': 'synthetic', 'version': 'test',
                              'closures': {'ROOT': ['ROOT', 'A09.0', 'P']}}
                        for name in ('diagnosis', 'procedure')}
        (self.path/'dictionaries.json').write_text(json.dumps(dictionaries))
        for field, namespace in [('principal_diagnosis', 'procedure'),
                                 ('secondary_procedures', 'diagnosis'), ('age', 'diagnosis'),
                                 ('sex', 'diagnosis'), ('drg.cc', 'procedure')]:
            rule = deepcopy(original)
            rule['when'] = {'op': 'not', 'arg': {'op': 'code_descendant_of',
                             'field': field, 'dictionary': namespace, 'code': 'ROOT'}}
            (self.path/'rules.jsonl').write_text(json.dumps(rule)+'\n')
            with self.subTest(field=field, namespace=namespace):
                self.assert_dip_rejected_before_case('invalid DIP rule')

    def test_membership_field_shape_is_checked_before_case_execution(self):
        original = json.loads((self.path/'rules.jsonl').read_text())
        for predicate in [
                {'op': 'in_set', 'field': 'all_diagnoses', 'set': 'synthetic-operations'},
                {'op': 'any_in_set', 'field': 'principal_procedure', 'set': 'synthetic-operations'},
                {'op': 'all_codes_present', 'field': 'principal_diagnosis', 'codes': ['A']},
                {'op': 'in_set', 'field': 'age', 'set': 'synthetic-operations'}]:
            rule = deepcopy(original)
            rule['when'] = {'op': 'not', 'arg': predicate}
            (self.path/'rules.jsonl').write_text(json.dumps(rule)+'\n')
            with self.subTest(predicate=predicate):
                self.assert_dip_rejected_before_case('invalid DIP rule')

    def test_bad_comparison_constants_fail_before_case_evaluation(self):
        original = json.loads((self.path/'rules.jsonl').read_text())
        for predicate in [{'op': 'eq', 'field': 'age', 'value': True},
                          {'op': 'gte', 'field': 'age', 'value': '70'},
                          {'op': 'eq', 'field': 'drg.cc', 'value': 1},
                          {'op': 'lt', 'field': 'principal_diagnosis', 'value': 'A'}]:
            rule = deepcopy(original)
            rule['when'] = {'op': 'not', 'arg': predicate}
            (self.path/'rules.jsonl').write_text(json.dumps(rule)+'\n')
            with self.subTest(predicate=predicate):
                self.assert_dip_rejected_before_case('invalid DIP rule')

    def test_duplicate_manifest_declaration_is_rejected_before_execution(self):
        path = self.path/'manifest.json'
        path.write_text(path.read_text().rstrip()[:-1] + ',"production_ready":true}')
        with patch('load_package.adapt_case', side_effect=AssertionError('must not evaluate')):
            with self.assertRaisesRegex(ValueError, 'duplicate object key: manifest.json'):
                group_package(self.path, CASE, mode='research')

    def test_hashed_ambiguous_sets_are_rejected_before_execution(self):
        (self.path/'sets.json').write_bytes(b'{"synthetic-operations":["X"],"synthetic-operations":["P"]}')
        self.rehash()
        with patch('load_package.adapt_case', side_effect=AssertionError('must not evaluate')):
            with self.assertRaisesRegex(ValueError, 'duplicate object key: sets.json'):
                group_package(self.path, CASE, mode='research')

    def test_external_sets_cannot_change_result_under_same_hash(self):
        before = group_package(self.path, CASE, mode='research')
        with self.assertRaisesRegex(ValueError, 'external sets differ'):
            group_package(self.path, CASE, {'synthetic-operations': ['X']}, mode='research')
        equal = group_package(self.path, CASE, {'synthetic-operations': {'P'}}, mode='research')
        self.assertEqual(before, equal)
        (self.path/'sets.json').write_text(json.dumps({'synthetic-operations': ['X']}))
        with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
            group_package(self.path, CASE, mode='research')
        self.rehash()
        changed = group_package(self.path, CASE, mode='research')
        self.assertEqual(changed['status'], 'ungrouped')
        self.assertNotEqual(before['artifact_hash'], changed['artifact_hash'])

    def test_missing_or_malformed_set_fails_before_case_evaluation(self):
        for value, message in [({}, 'missing package set'),
                               ({'synthetic-operations': 'P'}, 'invalid package sets'),
                               ({'synthetic-operations': [1]}, 'invalid package sets')]:
            with self.subTest(value=value):
                (self.path/'sets.json').write_text(json.dumps(value))
                self.rehash()
                with self.assertRaisesRegex(ValueError, message):
                    load_package(self.path)
        (self.path/'sets.json').write_text(json.dumps({'synthetic-operations': []}))
        self.rehash()
        self.assertEqual(group_package(self.path, CASE, mode='research')['status'], 'ungrouped')

    def test_production_gates_profile_and_applicability(self):
        self.verify_synthetic_fixture()
        result = group_package(self.path, CASE, context=CONTEXT)
        self.assertEqual(result['status'], 'grouped')
        self.assertEqual(result['details']['execution_mode'], 'production')
        for context in (None, dict(CONTEXT, region='other'), dict(CONTEXT, care_setting='other'),
                        dict(CONTEXT, reference_date='2026-08-31'), dict(CONTEXT, reference_date='2026-10-01'),
                        dict(CONTEXT, reference_date='2026-02-30'), dict(CONTEXT, reference_date=20260914)):
            with self.subTest(context=context), self.assertRaises(ValueError):
                group_package(self.path, CASE, context=context)
        for day in ('2026-09-01', '2026-09-30'):
            self.assertEqual(group_package(self.path, CASE, context=dict(CONTEXT, reference_date=day))['status'], 'grouped')
        self.profile['status'] = 'draft'
        self.rehash()
        with self.assertRaisesRegex(ValueError, 'verified semantic profile'):
            group_package(self.path, CASE, context=CONTEXT)
        self.profile['status'] = 'verified'
        self.manifest['gates']['golden_cases'] = False
        self.rehash()
        with self.assertRaisesRegex(ValueError, 'invalid manifest'):
            group_package(self.path, CASE, context=CONTEXT)

    def test_profile_identity_and_date_validation(self):
        self.manifest['semantic_profile'] = 'other'
        self.rehash()
        with self.assertRaisesRegex(ValueError, 'identity mismatch'):
            load_package(self.path)
        self.manifest['semantic_profile'] = 'synthetic'
        for start, end in [('2026-02-30', None), ('2026-09-30', '2026-09-01')]:
            self.manifest.update(effective_from=start, effective_until=end)
            self.rehash()
            with self.assertRaises(ValueError):
                load_package(self.path)

    def assert_dip_rejected_before_case(self, message):
        self.rehash()
        with self.assertRaisesRegex(ValueError, message):
            load_package(self.path)
        with patch('load_package.adapt_case', side_effect=AssertionError('case must not be evaluated')):
            with self.assertRaisesRegex(ValueError, message):
                group_package(self.path, {}, mode='research')

    def test_malformed_profiles_return_errors_before_semantic_traversal(self):
        original = deepcopy(self.profile)
        malformed = [None, [], 'profile',
                     dict(original, phases=[{}]), dict(original, phases=None),
                     dict(original, coverage_edges=None), dict(original, coverage_edges=[None]),
                     dict(original, coverage_edges=[{'from': [], 'to': {}, 'relation': 'dominates', 'condition': None}]),
                     dict(original, fact_providers=[{}])]
        for profile in malformed:
            with self.subTest(profile=profile):
                self.assertTrue(validate_profile(profile))
                self.assertTrue(validate_binding(self.manifest, profile, [], ()))
                self.profile = profile
                self.assert_dip_rejected_before_case('package binding invalid')

    def test_malformed_rule_identities_return_binding_errors(self):
        for rule in (None, [], 7, 'rule', {}, {'id': None}, {'id': []}, {'id': {}}, {'id': ''}):
            with self.subTest(rule=rule):
                (self.path/'rules.jsonl').write_text(json.dumps(rule)+'\n')
                self.assert_dip_rejected_before_case('invalid rule identity at index 0')
        self.assertEqual(validate_binding(self.manifest, self.profile, None, ()), ['rules must be a list'])

    def test_load_rejects_unsupported_dip_actions_and_rule_shape(self):
        original = json.loads((self.path/'rules.jsonl').read_text())
        for changes, message in [({'action': {'type': 'exclude', 'target': 'synthetic'}}, 'unsupported DIP action'),
                                 ({'action': {'type': 'derive_fact', 'target': 'synthetic'}}, 'unsupported DIP action'),
                                 ({'parent': 'synthetic-parent'}, 'phase or parent'),
                                 ({'phase': 'undeclared'}, 'phase or parent'),
                                 ({'priority': -1}, 'invalid DIP rule')]:
            with self.subTest(changes=changes):
                (self.path/'rules.jsonl').write_text(json.dumps(dict(original, **changes))+'\n')
                self.assert_dip_rejected_before_case(message)
        (self.path/'rules.jsonl').write_text((json.dumps(original)+'\n')*2)
        self.assert_dip_rejected_before_case('duplicate DIP rule id')

    def test_audit_only_source_sheets_cannot_be_wrapped_as_candidates(self):
        from dip_engine import group_dip
        sheets = ['五、不纳入分组的主要诊断', '五、不纳入分组的主要手术操作',
                  '三、诊断辅助细分-烧伤类病种', '三、诊断辅助细分-肿瘤类病种',
                  '三、诊断辅助细分-结核类病种', '附表—结核耐药诊断', '六、基层病种']
        original = json.loads((self.path/'rules.jsonl').read_text())
        for sheet in sheets:
            rule = deepcopy(original)
            rule['source']['sheet'] = sheet
            rule['when'] = {'op': 'literal', 'value': True}
            (self.path/'rules.jsonl').write_text(json.dumps(rule)+'\n')
            with self.subTest(sheet=sheet):
                self.assert_dip_rejected_before_case('no executable semantic adapter')
                with self.assertRaisesRegex(ValueError, 'no executable semantic adapter'):
                    group_dip([rule], CASE, {}, self.profile)

    def test_audit_attachment_is_hashed_but_never_executes(self):
        from dip_eligibility import compile_eligibility
        row = {'system': 'DIP', 'kind': 'eligibility_rule', 'id': 'audit-only',
               'source': {'sheet': '五、不纳入分组的主要诊断'}, 'raw': {'A': 'A09.0', 'B': 'synthetic'}}
        entry = compile_eligibility(row)
        self.assertEqual(entry['decision'], 'candidate')
        before = group_package(self.path, CASE, mode='research')
        attachment = self.path/'dip-eligibility-coverage.jsonl'
        attachment.write_text(json.dumps(entry)+'\n')
        self.rehash()
        after = group_package(self.path, CASE, mode='research')
        self.assertEqual(after['status'], 'grouped')
        self.assertEqual(after['group'], before['group'])
        self.assertNotEqual(after['artifact_hash'], before['artifact_hash'])
        attachment.write_text('{}\n')
        with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
            load_package(self.path)
        attachment.write_text(json.dumps(entry)+'\n')
        (self.path/'rules.jsonl').write_text(json.dumps(entry)+'\n')
        self.assert_dip_rejected_before_case('invalid DIP rule')

    def test_load_rejects_unsupported_dip_policies_and_expanded_cycles(self):
        original = deepcopy(self.profile)
        rule_id = json.loads((self.path/'rules.jsonl').read_text())['id']
        edge = {'from': 'early', 'to': 'rule:'+rule_id, 'relation': 'dominates', 'condition': None}
        for changes, message in [({'procedure_views': ['original', 'conservative']}, 'unsupported DIP procedure views'),
                                 ({'unknown_policy': 'profile_defined'}, 'unknown policy'),
                                 ({'coverage_edges': [dict(edge, relation='excludes')]}, 'unsupported DIP coverage'),
                                 ({'coverage_edges': [dict(edge, condition='age >= 70')]}, 'unsupported DIP coverage'),
                                 ({'coverage_edges': [edge]}, 'expanded dominance graph'),
                                 ({'phases': ['early', 'basic'],
                                   'coverage_edges': [dict(edge, to='phase:basic')]}, 'no executable rules')]:
            with self.subTest(changes=changes):
                self.profile = dict(deepcopy(original), **changes)
                self.assert_dip_rejected_before_case(message)

    def test_valid_dip_dominance_loads_and_preserves_unknown_trace(self):
        first = json.loads((self.path/'rules.jsonl').read_text())
        second = deepcopy(first)
        second.update(id='synthetic-unknown', when={'op': 'gte', 'field': 'age', 'value': 70})
        (self.path/'rules.jsonl').write_text(''.join(json.dumps(rule)+'\n' for rule in (first, second)))
        self.profile['coverage_edges'] = [{'from': 'rule:'+first['id'], 'to': 'rule:'+second['id'],
                                           'relation': 'dominates', 'condition': None}]
        self.rehash()
        self.assertEqual(len(load_package(self.path)['rules']), 2)
        result = group_package(self.path, CASE, mode='research')
        self.assertEqual(result['status'], 'grouped')
        self.assertEqual(result['details']['candidate_resolution']['unresolved_rule_ids'], [])
        self.assertEqual([event['outcome'] for event in result['trace']], ['matched', 'unknown'])

    def test_long_expanded_dip_chain_and_cycle_through_package(self):
        template = json.loads((self.path/'rules.jsonl').read_text())
        rules = []
        for index in range(1100):
            rule = deepcopy(template)
            rule.update(id=f'r{index}', phase=f'p{index}', priority=index,
                        when={'op': 'literal', 'value': index == 0})
            rules.append(rule)
        rules[-1]['when'] = {'op': 'gte', 'field': 'age', 'value': 70}
        (self.path/'rules.jsonl').write_text(''.join(json.dumps(rule)+'\n' for rule in rules))
        self.profile['phases'] = [rule['phase'] for rule in rules]
        # Raw edges are disconnected; phase aliases expand into a long rule chain.
        self.profile['coverage_edges'] = [
            {'from': f'phase:p{i}', 'to': f'rule:r{i+1}', 'relation': 'dominates', 'condition': None}
            for i in range(1099)]
        self.rehash()
        self.assertEqual(len(load_package(self.path)['rules']), 1100)
        result = group_package(self.path, CASE, mode='research')
        self.assertEqual(result['status'], 'grouped')
        resolution = result['details']['candidate_resolution']
        self.assertEqual(resolution['winner_rule_ids'], ['r0'])
        self.assertEqual(resolution['dominated_by'], {'r1099': ['r0']})
        self.assertEqual(result['trace'][-1]['outcome'], 'unknown')
        self.profile['coverage_edges'].append(
            {'from': 'phase:p1099', 'to': 'rule:r0', 'relation': 'dominates', 'condition': None})
        self.assert_dip_rejected_before_case('expanded dominance graph must form a DAG')

    def test_dip_resource_limits_apply_at_public_package_boundary(self):
        template = json.loads((self.path/'rules.jsonl').read_text())
        rules = []
        for index in range(3):
            rule = deepcopy(template)
            rule.update(id=f'r{index}', priority=index, when={'op': 'literal', 'value': index == 0})
            rules.append(rule)
        rules[-1]['when'] = {'op': 'gte', 'field': 'age', 'value': 70}
        (self.path/'rules.jsonl').write_text(''.join(json.dumps(rule)+'\n' for rule in rules))
        self.profile['coverage_edges'] = [
            {'from': f'rule:r{i}', 'to': f'rule:r{i+1}', 'relation': 'dominates', 'condition': None}
            for i in range(2)]
        self.rehash()
        expected = group_package(self.path, CASE, mode='research')
        for name, limit in [('dip_engine.MAX_DIP_RULES', 3), ('dip_engine.MAX_EXPANDED_EDGES', 2),
                            ('dip_engine.MAX_REACHABLE_PAIRS', 3), ('dip_engine.MAX_GRAPH_VISITS', 5),
                            ('validate_profile.MAX_DIP_PHASES', 1), ('validate_profile.MAX_DIP_COVERAGE_EDGES', 2)]:
            with self.subTest(name=name):
                with patch(name, limit):
                    self.assertEqual(group_package(self.path, CASE, mode='research'), expected)
                with patch(name, limit-1):
                    self.assert_dip_rejected_before_case('DIP graph resource limit exceeded')

    def test_raw_package_limits_apply_before_json_hashing_or_case_adaptation(self):
        expected = group_package(self.path, CASE, mode='research')
        sizes = [path.stat().st_size for path in self.path.iterdir()]
        for name, limit in [('MAX_FILE_BYTES', max(sizes)), ('MAX_PACKAGE_BYTES', sum(sizes)),
                            ('MAX_PACKAGE_FILES', len(sizes))]:
            with self.subTest(name=name):
                with patch('package_io.'+name, limit):
                    self.assertEqual(group_package(self.path, CASE, mode='research'), expected)
                with patch('package_io.'+name, limit-1), \
                        patch('load_package.json.loads', side_effect=AssertionError('must not parse JSON')), \
                        patch('load_package.artifact_hash_from_files', side_effect=AssertionError('must not hash')), \
                        patch('load_package.adapt_case', side_effect=AssertionError('must not adapt case')):
                    with self.assertRaisesRegex(ValueError, 'package resource limit exceeded'):
                        load_package(self.path)
                    with self.assertRaisesRegex(ValueError, 'package resource limit exceeded'):
                        group_package(self.path, {}, mode='research')

    def test_hash_and_execution_use_the_same_read_snapshot(self):
        expected = group_package(self.path, CASE, mode='research')
        def read_then_change(path):
            files = read_package_files(path)
            # Disk changes after capture must not alter this invocation's inputs.
            (Path(path)/'sets.json').write_text(json.dumps({'synthetic-operations': ['OTHER']}))
            return files
        with patch('load_package.read_package_files', side_effect=read_then_change):
            self.assertEqual(group_package(self.path, CASE, mode='research'), expected)
        with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
            group_package(self.path, CASE, mode='research')

    def test_package_json_depth_limits_precede_schema_and_case_processing(self):
        originals = read_package_files(self.path)
        nested = ('['*(MAX_JSON_DEPTH+1)+'0'+']'*(MAX_JSON_DEPTH+1)).encode()
        for name in ('manifest.json', 'semantic-profile.json', 'rules.jsonl', 'sets.json',
                     'dictionaries.json', 'drg-execution-plan.json'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                for original, data in originals.items():
                    (path/original).write_bytes(data)
                (path/name).write_bytes(nested)
                # Manifest/profile are decoded before hash verification; other
                # files need a valid hash to reach their respective decoder.
                if name not in ('manifest.json', 'semantic-profile.json'):
                    manifest = json.loads(originals['manifest.json'])
                    manifest['artifact_hash'] = artifact_hash(path)
                    (path/'manifest.json').write_text(json.dumps(manifest))
                with patch('load_package.adapt_case', side_effect=AssertionError('must not adapt')):
                    with self.assertRaisesRegex(ValueError, 'JSON resource limit exceeded: depth: '+name):
                        group_package(path, {}, mode='research')

    def test_package_json_budget_is_cumulative_across_files(self):
        observed = JSONBudget()
        with patch('load_package.JSONBudget', return_value=observed):
            expected = group_package(self.path, CASE, mode='research')
        with patch('bounded_json.MAX_JSON_TOKENS', observed.tokens):
            self.assertEqual(group_package(self.path, CASE, mode='research'), expected)
        with patch('bounded_json.MAX_JSON_TOKENS', observed.tokens-1):
            self.assert_dip_rejected_before_case('JSON resource limit exceeded: tokens: sets.json')

    def test_python_case_and_context_limits_block_engine_evaluation(self):
        cycle = []; cycle.append(cycle)
        case = dict(CASE, extensions={'synthetic.payload': cycle})
        with patch('load_package.group_dip', side_effect=AssertionError('must not group')):
            with self.assertRaisesRegex(ValueError, 'request JSON contains a cycle: case'):
                group_package(self.path, case, mode='research')
            self.verify_synthetic_fixture()
            with self.assertRaisesRegex(ValueError, 'request JSON contains a cycle: context'):
                group_package(self.path, CASE, context=dict(CONTEXT, region=cycle))

    def test_cli_rejects_oversized_case_context_and_deep_json_without_result(self):
        with tempfile.TemporaryDirectory() as directory:
            case_path, context_path = Path(directory)/'case.json', Path(directory)/'context.json'
            command = [sys.executable, str(ROOT/'scripts/group_cli.py'), str(self.path), str(case_path), '--mode', 'research']
            for source, limit, path in [('case', MAX_CASE_FILE_BYTES, case_path),
                                        ('context', MAX_CONTEXT_FILE_BYTES, context_path)]:
                case_path.write_text(json.dumps(CASE))
                with path.open('wb') as stream:
                    stream.truncate(limit+1)
                args = command + (['--context', str(context_path)] if source == 'context' else [])
                result = subprocess.run(args, capture_output=True, text=True, timeout=20)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')
                self.assertIn('request resource limit exceeded: file bytes: '+source, result.stderr)
            case_path.write_text('['*(MAX_JSON_DEPTH+1)+'0'+']'*(MAX_JSON_DEPTH+1))
            result = subprocess.run(command, capture_output=True, text=True, timeout=20)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '')
            self.assertIn('JSON resource limit exceeded: depth: case', result.stderr)

    def test_cli_requires_explicit_research_and_uses_package_sets(self):
        # Store the request outside the package, so it is not part of the artifact.
        with tempfile.TemporaryDirectory() as directory:
            case_path = Path(directory)/'case.json'
            case_path.write_text(json.dumps(CASE))
            command = [sys.executable, str(ROOT/'scripts/group_cli.py'), str(self.path), str(case_path)]
            blocked = subprocess.run(command, capture_output=True, text=True, timeout=20)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertEqual(blocked.stdout, '')
            allowed = subprocess.run(command+['--mode', 'research'], capture_output=True, text=True, timeout=20)
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            result = json.loads(allowed.stdout)
            self.assertEqual(result['status'], 'grouped')
            self.assertEqual(result['details']['execution_mode'], 'research')
