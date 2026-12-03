import copy
import json
import operator
import sys
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from drg_compiler import compile_drg, collect_sets
from runtime import evaluate, evaluate_rule, UNKNOWN
from case_adapter import adapt_case

CASE = {'principal_diagnosis': 'synthetic', 'diagnosis_code_system': 'synthetic',
        'diagnosis_code_system_version': 'test', 'procedure_code_system': 'synthetic',
        'procedure_code_system_version': 'test'}


class CountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as f:
            rows = [json.loads(line) for line in f]
        cls.row = next(r for r in rows if r['id'] == 'DRG:ADRG:260')
        cls.index = collect_sets(rows)
        cls.policy = {'source_sha256': cls.row['source']['sha256'], 'status': 'draft', 'count_mode': 'unique_codes'}

    def test_real_ic2_count_and_principal_requirement(self):
        candidate = compile_drg(self.row, self.index, count_policy=self.policy)
        Draft202012Validator(json.loads((ROOT/'schemas/rule-ir.schema.json').read_text())).validate(candidate['ir'])
        a, b = candidate['sets']['OP_IC2'][:2]
        for principal, secondary, complete, expected in [
            (a, [b], True, True), (a, [a], True, False), (a, [], True, False),
            (a, [], False, UNKNOWN), (a, [b], False, True), ('outside', [a,b], True, False),
        ]:
            facts = adapt_case(dict(CASE, principal_procedure=principal, secondary_procedures=secondary, procedures_complete=complete))
            self.assertEqual(evaluate(candidate['ir']['when'], facts, candidate['sets']), expected)
        facts = adapt_case(dict(CASE, principal_procedure=a, secondary_procedures=[]))
        self.assertIn('/case/procedures_complete', evaluate_rule(candidate['ir'], facts, candidate['sets'])['missing_paths'])
        occurrence = compile_drg(self.row, self.index, count_policy=dict(self.policy, count_mode='occurrences'))
        facts = adapt_case(dict(CASE, principal_procedure=a, secondary_procedures=[a], procedures_complete=True))
        self.assertIs(evaluate(occurrence['ir']['when'], facts, occurrence['sets']), True)
        self.assertNotEqual(candidate['count_policy_sha256'], occurrence['count_policy_sha256'])

    def test_interval_comparisons_against_finite_possible_counts(self):
        ops = {'eq': operator.eq, 'lt': operator.lt, 'lte': operator.le, 'gt': operator.gt, 'gte': operator.ge}
        for lower in range(4):
            for target in range(5):
                for name, comparison in ops.items():
                    expr = {'op': 'count_intersection', 'field': 'all_procedures', 'set': 'S',
                            'comparison': name, 'value': target, 'count_mode': 'unique_codes'}
                    possibilities = [comparison(n, target) for n in range(lower, 4)]
                    expected = True if all(possibilities) else False if not any(possibilities) else UNKNOWN
                    self.assertEqual(evaluate(expr, {'all_procedures': ['a','b','c'][:lower], 'all_procedures_complete': False}, {'S': ['a','b','c']}), expected)

    def test_unbounded_occurrences_and_empty_set(self):
        expr = {'op': 'count_intersection', 'field': 'all_procedures', 'set': 'S',
                'comparison': 'eq', 'value': 2, 'count_mode': 'occurrences'}
        self.assertEqual(evaluate(expr, {'all_procedures': ['a','a']}, {'S':['a']}), UNKNOWN)
        self.assertIs(evaluate(dict(expr, comparison='gte'), {'all_procedures':['a','a']}, {'S':['a']}), True)
        self.assertIs(evaluate(expr, {'all_procedures':['a','a','a']}, {'S':['a']}), False)
        self.assertIs(evaluate(dict(expr, value=0), {}, {'S':[]}), True)
        with self.assertRaisesRegex(ValueError, 'missing count set'):
            evaluate(expr, {}, {})

    def test_missing_policy_and_unsupported_count_are_rejected(self):
        self.assertIsNone(compile_drg(self.row, self.index))
        with self.assertRaises(ValueError):
            compile_drg(self.row, self.index, count_policy=dict(self.policy, source_sha256='0'*64))
        for text in ['length(OP_IC2)>=2', 'length(OP_IC2 ∩ {ZYSS, QTSS})>=2.5',
                     'length(OP_IC2 ∩ {ZYZD, QTZD})>=2', 'length(MISSING ∩ {ZYSS, QTSS})>=2']:
            row = copy.deepcopy(self.row); row['raw']['C'] = text
            self.assertIsNone(compile_drg(row, self.index, count_policy=self.policy))

    def test_reversed_count_comparison(self):
        row = copy.deepcopy(self.row)
        row['raw']['C'] = '2<=length({ZYSS, QTSS} ∩ OP_IC2)'
        result = compile_drg(row, self.index, count_policy=self.policy)
        self.assertEqual(result['ir']['when']['comparison'], 'gte')
