"""Counterfactual precedence tests; expected behavior is not clinical approval."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from dip_audit_io import read_audit_rows
from dip_mixed_expression import parse_mixed_operation
from dip_table_compiler import is_table_row, lower_table, TableLoweringError
from compile_rules import compile_report
from build_draft_package import build
from load_package import group_package, load_package
from profile_dip_mixed_study import make_policy, compare_row, first_code
from rule_syntax import dip_expression, SyntaxFailure


class MixedStudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows, _ = read_audit_rows(ROOT/'docs/rule-analysis/audit/rows.jsonl', is_table_row)
        cls.rows = {r['raw']['A']+r['raw']['B']: r for r in rows}
        cls.base = json.loads((ROOT/'docs/rule-analysis/dip-related-blank-policy.draft.json').read_text())

    def test_all_source_mixed_rows_have_distinguishing_witness_and_keep_default_block(self):
        rows = [r for r in self.rows.values() if '+' in r['raw'].get('G', '') and '|' in r['raw'].get('G', '')]
        self.assertEqual(len(rows), 23)
        for row in rows:
            with self.subTest(row=row['raw']['B']):
                with self.assertRaises(TableLoweringError) as caught:
                    lower_table(row, self.base)
                self.assertEqual(caught.exception.diagnostic['code'], 'E_MIXED_PRECEDENCE')
                review = compare_row(row, self.base)
                self.assertFalse(review['approved'])
                witness = review['truth_table']['minimal_distinguishing_case']
                self.assertEqual(witness['observed_predicates'], {'and_first': True, 'or_first': False})
                self.assertEqual(witness['with_incomplete_procedures'], {'and_first': True, 'or_first': 'unknown'})
                self.assertEqual(review['controls']['all_codes_incomplete'], {'and_first': True, 'or_first': True})
                self.assertEqual(review['controls']['empty_complete'], {'and_first': False, 'or_first': False})
                self.assertEqual(review['controls']['empty_incomplete'], {'and_first': 'unknown', 'or_first': 'unknown'})

    def test_exact_row_binding_no_global_precedence_and_draft_only(self):
        row = self.rows['BX139']
        policy = make_policy(self.base, row, 'or_first')
        candidate = lower_table(row, policy)
        self.assertEqual(candidate['source_row_sha256'], policy['mixed_expression_policies'][row['id']]['source_row_sha256'])
        self.assertIn('G122', candidate['source_map']['/when/args/2'])
        self.assertEqual(candidate['interpretation']['mixed_expression_policy']['precedence'], 'or_first')
        with self.assertRaises(TableLoweringError):
            lower_table(self.rows['BX140'], policy)
        for column in ['C', 'E', 'G', 'H']:
            edited = copy.deepcopy(row)
            edited['raw'][column] += ' '
            with self.subTest(column=column), self.assertRaisesRegex(TableLoweringError, 'exact merged source row'):
                lower_table(edited, policy)
        for key, value in [('status', 'verified'), ('column', 'E'), ('precedence', 'guessed')]:
            changed = copy.deepcopy(policy)
            changed['mixed_expression_policies'][row['id']][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                lower_table(row, changed)
        simple = self.rows['BX282']
        with self.assertRaisesRegex(TableLoweringError, 'requires a mixed'):
            lower_table(simple, make_policy(self.base, simple, 'or_first'))

    def test_parser_rejects_unsupported_operands_and_enforces_budgets(self):
        for value in ['11.11+22.22|', '(11.11+22.22)|33.33', '11.11+unknown|33.33',
                      '11.11|22.22', '11.11+22.22', '11.11+22.22|33.33;exec()']:
            with self.subTest(value=value), self.assertRaises(SyntaxFailure):
                parse_mixed_operation(value, 'or_first')
        with patch('dip_mixed_expression.MAX_OPERANDS', 2), self.assertRaisesRegex(SyntaxFailure, 'operand limit'):
            parse_mixed_operation('11.11+22.22|33.33', 'or_first')
        with patch('dip_mixed_expression.MAX_EXPRESSION_BYTES', 2), self.assertRaisesRegex(SyntaxFailure, 'byte limit'):
            parse_mixed_operation('11.11+22.22|33.33', 'or_first')
        with patch('profile_dip_mixed_study.MAX_TRUTH_CODES', 2), self.assertRaisesRegex(ValueError, 'code limit'):
            compare_row(self.rows['BX139'], self.base)

    def test_compiler_and_review_export_preserve_scoped_policy_and_pending_decisions(self):
        row = self.rows['BX139']
        policy = make_policy(self.base, row, 'or_first')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path/'rows.jsonl').write_text(json.dumps(row)+'\n'+json.dumps(self.rows['BX140'])+'\n')
            report = compile_report(path, dip_table_policy=policy)
            self.assertEqual([c['ir']['id'] for c in report['lowered_candidates']], [row['id']])
            self.assertEqual(report['dip_table_rejections'][0]['code'], 'E_MIXED_PRECEDENCE')
            self.assertFalse(report['production_ready'])
            build(path, path/'review', dip_table_policy=policy)
            self.assertEqual(json.loads((path/'review/dip-table-policy.json').read_text()), policy)
            decisions = json.loads((path/'review/semantic-decisions.json').read_text())
            self.assertTrue(decisions)
            self.assertTrue(all(d['status'] == 'pending' for d in decisions))

    def package(self, path, precedence):
        row, blank = self.rows['BX139'], self.rows['BX143']
        policy = make_policy(self.base, row, precedence)
        candidates = [lower_table(r, policy) for r in (row, blank)]
        profile = {'profile_id': 'mixed-study', 'system': 'DIP', 'version': '3.0',
                   'dictionary_match': 'profile_defined', 'count_mode': 'unique_codes',
                   'unknown_policy': 'block', 'default_rule_policy': 'explicit_last',
                   'entry_policy': 'profile_defined', 'procedure_views': ['original'], 'phases': ['merge'],
                   'fact_providers': [], 'status': 'draft', 'evidence': ['Synthetic local pair hypothesis only'],
                   'coverage_edges': [{'from': 'rule:'+row['id'], 'to': 'rule:'+blank['id'],
                                       'relation': 'dominates', 'condition': None}]}
        dictionary = {'diagnosis': {'code_system': 'synthetic', 'version': 'mixed-study',
                                   'closures': {'C34': ['C34']}}}
        for name, value in [('semantic-profile.json', profile), ('dictionaries.json', dictionary),
                            ('dip-table-policy.json', policy),
                            ('sets.json', {k:v for c in candidates for k,v in c['sets'].items()})]:
            (path/name).write_text(json.dumps(value))
        (path/'rules.jsonl').write_text(''.join(json.dumps(c['ir'])+'\n' for c in candidates))
        manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
        manifest.update(semantic_profile='mixed-study', source_sha256=[policy['source_sha256']],
                        code_dictionary_versions={'diagnosis': 'mixed-study', 'procedure': 'mixed-study'},
                        code_dictionary_systems={'diagnosis': 'synthetic', 'procedure': 'synthetic'})
        (path/'manifest.json').write_text(json.dumps(manifest))
        manifest['artifact_hash'] = artifact_hash(path)
        (path/'manifest.json').write_text(json.dumps(manifest))
        return [c['ir']['action']['target'] for c in candidates], manifest

    def test_distinguishing_case_and_unknown_through_public_package_boundary(self):
        principal = first_code(dip_expression(self.rows['BX139']['raw']['E'], 'OP'))
        case = {'principal_diagnosis': 'C34', 'principal_procedure': principal,
                'secondary_procedures': ['40.5906'], 'procedures_complete': True,
                'diagnosis_code_system': 'synthetic', 'diagnosis_code_system_version': 'mixed-study',
                'procedure_code_system': 'synthetic', 'procedure_code_system_version': 'mixed-study'}
        for precedence in ['and_first', 'or_first']:
            with self.subTest(precedence=precedence), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                (specific, broad), manifest = self.package(path, precedence)
                self.assertEqual(group_package(path, case, mode='research')['group'],
                                 specific if precedence == 'and_first' else broad)
                partial = group_package(path, dict(case, procedures_complete=False), mode='research')
                self.assertEqual(partial['status'], 'grouped' if precedence == 'and_first' else 'insufficient_data')
                if precedence == 'or_first':
                    self.assertIsNone(partial['group'])
                complete = dict(case, secondary_procedures=['32.2001', '40.5906'])
                self.assertEqual(group_package(path, complete, mode='research')['group'], specific)
                with self.assertRaisesRegex(ValueError, 'production execution requires'):
                    group_package(path, case)
                # Even relabeling manifest/profile cannot promote draft table policies.
                manifest.update(status='verified', production_ready=True, effective_from='2026-01-01',
                                review_evidence=['synthetic-test-only'], code_license='synthetic-test-only',
                                rules_license='synthetic-test-only')
                manifest['gates'] = {k:True for k in manifest['gates']}
                profile = json.loads((path/'semantic-profile.json').read_text())
                profile['status'] = 'verified'
                (path/'semantic-profile.json').write_text(json.dumps(profile))
                (path/'manifest.json').write_text(json.dumps(manifest))
                manifest['artifact_hash'] = artifact_hash(path)
                (path/'manifest.json').write_text(json.dumps(manifest))
                with self.assertRaisesRegex(ValueError, 'draft DIP table policies'):
                    group_package(path, case)

    def test_package_policy_integrity_is_checked_in_research_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            _, manifest = self.package(path, 'or_first')
            policy = json.loads((path/'dip-table-policy.json').read_text())
            policy['source_sha256'] = '0'*64
            (path/'dip-table-policy.json').write_text(json.dumps(policy))
            manifest['artifact_hash'] = artifact_hash(path)
            (path/'manifest.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'policy source or system mismatch'):
                load_package(path)


if __name__ == '__main__':
    unittest.main()
