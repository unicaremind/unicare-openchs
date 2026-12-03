import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from drg_compiler import compile_drg, collect_sets
from case_adapter import adapt_case
from runtime import evaluate, evaluate_rule, UNKNOWN
from list_membership import validate_list_policy
from jsonschema import Draft202012Validator

CASE = {'principal_diagnosis': 'outside', 'diagnosis_code_system': 'synthetic',
        'diagnosis_code_system_version': 'test', 'procedure_code_system': 'synthetic',
        'procedure_code_system_version': 'test'}


class ListMembershipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as f:
            rows = [json.loads(line) for line in f]
        cls.rows = {r['id']: r for r in rows}
        cls.index = collect_sets(rows)
        cls.base = cls.rows['DRG:ADRG:3']
        cls.policy = {'source_sha256': cls.base['source']['sha256'], 'status': 'draft',
                      'list_quantifier': 'any', 'field_collection': 'union', 'set_collection': 'union'}

    def compile(self, expr):
        row = copy.deepcopy(self.base)
        row['raw']['C'] = expr
        return compile_drg(row, self.index, list_policy=self.policy)

    def test_combined_operations_known_positive_and_unknown_negative(self):
        candidate = self.compile('{ZYSS, QTSS} in OP_AA1')
        code = candidate['sets']['OP_AA1'][0]
        for patch, expected in [
            ({'principal_procedure': code}, True),
            ({'secondary_procedures': [code]}, True),
            ({'secondary_procedures': ['outside']}, UNKNOWN),
            ({'principal_procedure': None, 'secondary_procedures': [], 'procedures_complete': True}, False),
        ]:
            facts = adapt_case(dict(CASE, **patch))
            self.assertEqual(evaluate(candidate['ir']['when'], facts, candidate['sets']), expected)
        negative = self.compile('{ZYSS, QTSS} not in OP_AA1')
        self.assertEqual(evaluate(negative['ir']['when'], adapt_case(CASE), negative['sets']), UNKNOWN)
        event = evaluate_rule(negative['ir'], adapt_case(CASE), negative['sets'])
        self.assertIn('/case/procedures_complete', event['missing_paths'])

    def test_set_collection_means_any_set_under_explicit_policy(self):
        candidate = self.compile('QTZD in {DI_Z01, DI_Z02}')
        self.assertEqual(candidate['ir']['when']['op'], 'any')
        first, second = map(set, (candidate['sets']['DI_Z01'], candidate['sets']['DI_Z02']))
        code = next(iter(second - first))
        facts = adapt_case(dict(CASE, secondary_diagnoses=[code]))
        self.assertIs(evaluate(candidate['ir']['when'], facts, candidate['sets']), True)
        facts = adapt_case(dict(CASE, secondary_diagnoses=[]))
        self.assertIs(evaluate(candidate['ir']['when'], facts, candidate['sets']), False)
        self.assertEqual(evaluate(candidate['ir']['when'], adapt_case(CASE), candidate['sets']), UNKNOWN)

    def test_diagnosis_union_uses_principal_and_retains_completeness(self):
        candidate = self.compile('{ZYZD, QTZD} in DI_PS1')
        code = candidate['sets']['DI_PS1'][0]
        facts = adapt_case(dict(CASE, principal_diagnosis=code))
        self.assertIs(evaluate(candidate['ir']['when'], facts, candidate['sets']), True)
        self.assertEqual(evaluate(candidate['ir']['when'], adapt_case(CASE), candidate['sets']), UNKNOWN)

    def test_policy_missing_wrong_source_and_unsupported_operands(self):
        row = copy.deepcopy(self.base)
        row['raw']['C'] = 'QTSS in OP_AA1'
        self.assertIsNone(compile_drg(row, self.index))
        with self.assertRaises(ValueError):
            compile_drg(row, self.index, list_policy=dict(self.policy, source_sha256='0'*64))
        with self.assertRaises(ValueError):
            validate_list_policy(dict(self.policy, list_quantifier='all'))
        for expr in ('{ZYZD, QTSS} in OP_AA1', 'QTZD in OP_AA1', 'QTSS in {OP_AA1, MISSING}',
                     'length(OP_AA1 ∩ {ZYSS, QTSS})>=2', 'QTZD in {CC, MCC}'):
            self.assertIsNone(self.compile(expr), expr)

    def test_official_trauma_and_combination_rules_lower_to_valid_ir(self):
        validator = Draft202012Validator(json.loads((ROOT/'schemas/rule-ir.schema.json').read_text()))
        for identifier in ('DRG:MDC:5', 'DRG:ADRG:452'):
            candidate = compile_drg(self.rows[identifier], self.index, list_policy=self.policy)
            self.assertIsNotNone(candidate)
            validator.validate(candidate['ir'])
            self.assertIn('list_membership_policy_review', candidate['remaining_requirements'])
            self.assertIsNotNone(candidate['list_policy_sha256'])
            self.assertFalse(candidate['production_ready'])
