"""Source predicate tests; all policies and dictionaries remain research-only."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from case_adapter import adapt_case
from compile_rules import compile_report
from build_draft_package import build
from dip_table_compiler import lower_table, is_table_row, TableLoweringError, validate_table_policy
from load_package import group_package, load_package
from runtime import evaluate, UNKNOWN
from profile_dip_tables import verify_source_rows

BASIC = '四、基础规则下的核心病种'
MERGE = '二、并项规则下的核心病种'
CASE = {'principal_diagnosis': 'A40', 'diagnosis_code_system': 'synthetic-diagnosis',
        'diagnosis_code_system_version': 'table-test', 'procedure_code_system': 'synthetic-procedure',
        'procedure_code_system_version': 'table-test'}


class DIPTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {}
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            for line in stream:
                row = json.loads(line)
                if is_table_row(row):
                    cls.rows[(row['source']['sheet'], row['source']['row'])] = row
        cls.policy = json.loads((ROOT/'docs/rule-analysis/dip-table-policy.draft.json').read_text())
        cls.validator = Draft202012Validator(json.loads((ROOT/'schemas/rule-ir.schema.json').read_text()))

    def candidate(self, sheet, number, **changes):
        return lower_table(self.rows[(sheet, number)], dict(self.policy, **changes))

    def test_basic_principal_operation_and_no_prefix_guessing(self):
        candidate = self.candidate(BASIC, 21)
        dictionary = {'diagnosis': {'code_system': 'synthetic-diagnosis', 'version': 'table-test',
                                   'closures': {'A40': ['A40', 'synthetic-child']}}}
        for diagnosis, principal, secondary, expected in [
            ('A40', '96.7101', [], True), ('synthetic-child', '96.7101', [], True),
            ('A40.unlisted', '96.7101', [], False), ('A40', 'outside', ['96.7101'], False),
            ('A40', None, ['96.7101'], False), ('outside', '96.7101', [], False)]:
            case = dict(CASE, principal_diagnosis=diagnosis, principal_procedure=principal,
                        secondary_procedures=secondary, procedures_complete=True)
            self.assertEqual(evaluate(candidate['ir']['when'], adapt_case(case), candidate['sets'], dictionary), expected)
        self.assertEqual(evaluate(candidate['ir']['when'], adapt_case(CASE), candidate['sets'], dictionary), UNKNOWN)
        with self.assertRaisesRegex(ValueError, 'missing dictionary closure'):
            evaluate(candidate['ir']['when'], adapt_case(CASE), candidate['sets'], {})
        self.assertEqual(candidate['source_map']['/when/args/0'], ['C21'])
        self.assertEqual(candidate['source_map']['/when/args/1'], ['E21'])

    def test_principal_alternatives_and_case_sensitive_operation_codes(self):
        candidate = self.candidate(BASIC, 401, diagnosis_match='exact')
        for operation, expected in [('43.4100x021', True), ('43.4107', True), ('43.4100X021', False), ('outside', False)]:
            facts = {'principal_diagnosis': 'D13.1', 'principal_procedure': operation}
            self.assertEqual(evaluate(candidate['ir']['when'], facts, candidate['sets']), expected)
        self.assertEqual(candidate['source_map']['/when/args/1/args/1'], ['E401'])

    def test_related_alternatives_use_explicit_view(self):
        candidate = self.candidate(MERGE, 44, diagnosis_match='exact')
        for procedures, complete, expected in [(['99.2800x005'], True, True), (['99.2801'], False, True),
                                               ([], True, False), ([], False, UNKNOWN), (['outside'], False, UNKNOWN)]:
            facts = adapt_case(dict(CASE, principal_diagnosis='C11', principal_procedure='99.2503',
                                    secondary_procedures=procedures, procedures_complete=complete))
            self.assertEqual(evaluate(candidate['ir']['when'], facts, candidate['sets']), expected)
        # Distinguish a main operation reused as related from a genuinely secondary one.
        row = copy.deepcopy(self.rows[(MERGE, 44)])
        row['raw']['G'] = '99.2503'
        case = adapt_case(dict(CASE, principal_diagnosis='C11', principal_procedure='99.2503',
                               secondary_procedures=[], procedures_complete=True))
        for scope, expected in [('secondary_procedures', False), ('all_procedures', True)]:
            output = lower_table(row, dict(self.policy, diagnosis_match='exact', related_scope=scope))
            self.assertEqual(evaluate(output['ir']['when'], case, output['sets']), expected)

    def test_related_conjunction_needs_both_codes(self):
        candidate = self.candidate(MERGE, 171, diagnosis_match='exact')
        for procedures, complete, expected in [(['40.2905', '65.6300'], True, True),
                                               (['65.6300', '40.2905'], False, True),
                                               (['40.2905', '40.2905'], True, False),
                                               (['40.2905'], False, UNKNOWN), ([], True, False)]:
            facts = adapt_case(dict(CASE, principal_diagnosis='C54', principal_procedure='68.4100',
                                    secondary_procedures=procedures, procedures_complete=complete))
            self.assertEqual(evaluate(candidate['ir']['when'], facts, candidate['sets']), expected)

    def test_empty_conditions_are_policy_choices_not_missing_values(self):
        with self.assertRaises(TableLoweringError):
            self.candidate(BASIC, 3)
        with self.assertRaises(TableLoweringError):
            self.candidate(MERGE, 3)
        for strategy, principal, secondary, complete, expected in [
            ('unrestricted', 'anything', [], True, True),
            ('no_principal_procedure', None, ['anything'], True, True),
            ('no_principal_procedure', None, [], False, UNKNOWN),
            ('no_principal_procedure', 'anything', [], False, False),
            ('no_procedures', None, ['anything'], True, False),
            ('no_procedures', None, [], True, True),
            ('no_procedures', None, [], False, UNKNOWN)]:
            candidate = self.candidate(BASIC, 3, diagnosis_match='exact', principal_blank=strategy)
            self.validator.validate(candidate['ir'])
            case = dict(CASE, principal_diagnosis='A01.0', principal_procedure=principal,
                        secondary_procedures=secondary, procedures_complete=complete)
            self.assertEqual(evaluate(candidate['ir']['when'], adapt_case(case), candidate['sets']), expected)
        for scope, expected in [('secondary_procedures', True), ('all_procedures', False)]:
            candidate = self.candidate(MERGE, 3, diagnosis_match='exact', related_scope=scope,
                                       related_blank='no_related_procedures')
            case = dict(CASE, principal_diagnosis='A09.0', principal_procedure='45.2302',
                        secondary_procedures=[], procedures_complete=True)
            self.assertEqual(evaluate(candidate['ir']['when'], adapt_case(case), candidate['sets']), expected)

    def test_all_mixed_rows_reject_whole_expression(self):
        rows = [row for row in self.rows.values() if '+' in row['raw'].get('G', '') and '|' in row['raw'].get('G', '')]
        self.assertEqual(len(rows), 23)
        for row in rows:
            with self.subTest(row=row['id']), self.assertRaises(TableLoweringError) as caught:
                lower_table(row, self.policy)
            self.assertEqual(caught.exception.diagnostic['code'], 'E_MIXED_PRECEDENCE')
            self.assertEqual(caught.exception.diagnostic['cell'], 'G' + str(row['source']['row']))

    def test_policy_source_shape_and_unsupported_diagnosis_fail_closed(self):
        with self.assertRaises(TableLoweringError):
            lower_table(self.rows[(BASIC, 21)], None)
        with self.assertRaises(TableLoweringError):
            self.candidate(BASIC, 21, source_sha256='0'*64)
        for change in ({'status': 'verified'}, {'mixed_precedence': 'and_first'}, {'related_scope': 'guessed'}):
            with self.assertRaises(ValueError):
                validate_table_policy(dict(self.policy, **change))
        for column, value in [('C', 'M47.000+G99.2*'), ('C', 'M47.0+'), ('C', 'C00-C75'),
                              ('C', 'A40|C00-C75'), ('I', '新增限定条件'), ('E', '96.7101+96.7201')]:
            row = copy.deepcopy(self.rows[(BASIC, 21)])
            row['raw'][column] = value
            with self.subTest(column=column, value=value), self.assertRaises(TableLoweringError):
                lower_table(row, self.policy)

    @unittest.skipUnless((ROOT/'docs/304d49bda67940e89dd9e401b01ae672.xlsx').exists(), 'requires local DIP workbook')
    def test_source_verifier_detects_edited_cells_and_missing_rows(self):
        rows = list(self.rows.values())
        workbook = ROOT/'docs/304d49bda67940e89dd9e401b01ae672.xlsx'
        edited = copy.deepcopy(rows[0])
        edited['raw']['C'] = 'fabricated'
        with self.assertRaisesRegex(ValueError, 'differs from source workbook'):
            verify_source_rows(workbook, [edited] + rows[1:], self.policy['source_sha256'])
        edited = copy.deepcopy(rows[0])
        edited['source']['cells'] = ['C999999']
        with self.assertRaisesRegex(ValueError, 'differs from source workbook'):
            verify_source_rows(workbook, [edited] + rows[1:], self.policy['source_sha256'])
        with self.assertRaisesRegex(ValueError, 'coverage differs'):
            verify_source_rows(workbook, rows[1:], self.policy['source_sha256'])

    def test_procedure_descendant_known_absence_is_false(self):
        candidate = self.candidate(BASIC, 21, diagnosis_match='exact', procedure_match='descendant')
        dictionary = {'procedure': {'code_system': 'synthetic-procedure', 'version': 'table-test',
                                   'closures': {'96.7101': ['96.7101', 'synthetic-child']}}}
        for principal, complete, expected in [(None, True, False), (None, False, UNKNOWN), ('synthetic-child', True, True)]:
            case = dict(CASE, principal_procedure=principal, secondary_procedures=[], procedures_complete=complete)
            self.assertEqual(evaluate(candidate['ir']['when'], adapt_case(case), candidate['sets'], dictionary), expected)

    def test_table_compiler_is_used_by_report_and_review_builder(self):
        rows = [self.rows[(BASIC, 21)], self.rows[(BASIC, 3)], self.rows[(MERGE, 34)]]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path/'rows.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in rows))
            report = compile_report(path, dip_table_policy=self.policy)
            self.assertEqual(len(report['lowered_candidates']), 1)
            self.assertEqual(len(report['dip_table_coverage']), 3)
            self.assertEqual(len(report['dip_table_rejections']), 2)
            self.assertFalse(report['production_ready'])
            built = build(path, path/'review', dip_table_policy=self.policy)
            self.assertEqual(built['rules_by_system']['DIP'], 1)
            self.assertEqual(json.loads((path/'review/dip-table-policy.json').read_text()), self.policy)
            self.assertEqual(len((path/'review/dip-table-coverage.jsonl').read_text().splitlines()), 3)

    def test_real_basic_and_merge_rules_through_public_package_boundary(self):
        candidate = self.candidate(BASIC, 21)
        merged = self.candidate(MERGE, 171)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            profile = {'profile_id': 'table-test', 'system': 'DIP', 'version': '3.0', 'dictionary_match': 'profile_defined',
                       'count_mode': 'unique_codes', 'unknown_policy': 'block', 'default_rule_policy': 'explicit_last',
                       'entry_policy': 'profile_defined', 'procedure_views': ['original'], 'phases': ['basic', 'merge'],
                       'coverage_edges': [], 'fact_providers': [], 'evidence': ['synthetic-only'], 'status': 'draft'}
            dictionary = {'diagnosis': {'code_system': 'synthetic-diagnosis', 'version': 'table-test',
                                       'closures': {'A40': ['A40', 'synthetic-child'], 'C54': ['C54']}}}
            for name, value in [('semantic-profile.json', profile), ('sets.json', {**candidate['sets'], **merged['sets']}),
                                ('dictionaries.json', dictionary), ('dip-table-policy.json', self.policy)]:
                (path/name).write_text(json.dumps(value))
            (path/'rules.jsonl').write_text(''.join(json.dumps(item['ir'])+'\n' for item in [candidate, merged]))
            manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
            manifest.update(semantic_profile='table-test', source_sha256=[self.policy['source_sha256']],
                            code_dictionary_versions={'diagnosis': 'table-test', 'procedure': 'table-test'},
                            code_dictionary_systems={'diagnosis': 'synthetic-diagnosis', 'procedure': 'synthetic-procedure'})
            (path/'manifest.json').write_text(json.dumps(manifest))
            manifest['artifact_hash'] = artifact_hash(path)
            (path/'manifest.json').write_text(json.dumps(manifest))
            case = dict(CASE, principal_diagnosis='synthetic-child', principal_procedure='96.7101')
            with self.assertRaisesRegex(ValueError, 'production execution requires'):
                group_package(path, case)
            result = group_package(path, case, mode='research')
            self.assertEqual(result['group'], candidate['ir']['action']['target'])
            self.assertEqual(result['details']['candidate_resolution']['winner_rule_ids'], [candidate['ir']['id']])
            self.assertEqual(result['trace'][0]['source']['sha256'], self.policy['source_sha256'])
            self.assertFalse(result['details']['production_ready'])
            self.assertEqual(group_package(path, CASE, mode='research')['status'], 'insufficient_data')
            merge_case = dict(CASE, principal_diagnosis='C54', principal_procedure='68.4100',
                              secondary_procedures=['40.2905', '65.6300'], procedures_complete=False)
            self.assertEqual(group_package(path, merge_case, mode='research')['group'], merged['ir']['action']['target'])
            merge_case['secondary_procedures'] = ['40.2905']
            self.assertEqual(group_package(path, merge_case, mode='research')['status'], 'insufficient_data')
            merge_case['procedures_complete'] = True
            self.assertEqual(group_package(path, merge_case, mode='research')['status'], 'ungrouped')
            with self.assertRaisesRegex(ValueError, 'case dictionary binding mismatch'):
                group_package(path, dict(case, diagnosis_code_system_version='other'), mode='research')
            dictionary['diagnosis']['closures'] = {}
            (path/'dictionaries.json').write_text(json.dumps(dictionary))
            manifest['artifact_hash'] = artifact_hash(path)
            (path/'manifest.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'missing dictionary closure'):
                load_package(path)
