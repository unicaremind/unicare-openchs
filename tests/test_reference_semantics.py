"""Synthetic regressions informed by reference analysis, not copied clinical rules."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from runtime import evaluate, evaluate_rule
from case_adapter import adapt_case
from count_intersection import evaluate_count


class ReferenceSemanticsTests(unittest.TestCase):
    def test_missing_named_set_is_not_a_negative_or_unknown_match(self):
        for op, field, value in [('in_set', 'principal_diagnosis', 'D'),
                                  ('any_in_set', 'secondary_diagnoses', ['D'])]:
            predicate = {'op': op, 'field': field, 'set': 'absent'}
            for expr in (predicate, {'op': 'not', 'arg': predicate}):
                for case in ({field: value}, {}):
                    with self.subTest(op=op, case=case), self.assertRaisesRegex(ValueError, 'missing membership set'):
                        evaluate(expr, case, {})

    def test_declared_empty_set_is_distinct_from_missing_set(self):
        predicate = {'op': 'in_set', 'field': 'principal_diagnosis', 'set': 'empty'}
        self.assertFalse(evaluate(predicate, {'principal_diagnosis': 'D'}, {'empty': set()}))
        self.assertEqual(evaluate(predicate, {}, {'empty': set()}), 'unknown')

    def test_trace_match_is_evaluated_not_inferred_from_a_rule_label(self):
        rule = {'id': 'synthetic-severe', 'phase': 'drg', 'priority': 1,
                'when': {'op': 'eq', 'field': 'drg.mcc', 'value': True},
                'action': {'type': 'candidate', 'target': 'severe'}, 'source': {}}
        for value, outcome, matched in [(True, 'matched', True), (False, 'not_matched', False),
                                        (None, 'unknown', None)]:
            event = evaluate_rule(rule, {'drg.mcc': value}, {})
            self.assertEqual(event['outcome'], outcome)
            self.assertIs(event['matched'], matched)
            self.assertEqual(event['target'], 'severe' if matched else None)

    def test_blank_and_nonnumeric_age_cannot_become_zero(self):
        base = {'principal_diagnosis': 'D', 'diagnosis_code_system': 'synthetic',
                'diagnosis_code_system_version': 'test', 'procedure_code_system': 'synthetic',
                'procedure_code_system_version': 'test'}
        for age in ('', 'invalid', '0'):
            with self.subTest(age=age), self.assertRaises(ValueError):
                adapt_case(dict(base, age=age))
        predicate = {'op': 'eq', 'field': 'age', 'value': 0}
        self.assertEqual(evaluate(predicate, adapt_case(base), {}), 'unknown')
        self.assertTrue(evaluate(predicate, adapt_case(dict(base, age=0)), {}))

    def test_duplicate_operation_is_not_two_distinct_codes(self):
        predicate = {'op': 'count_intersection', 'field': 'all_procedures', 'set': 'operations',
                     'count_mode': 'unique_codes', 'comparison': 'gte', 'value': 2}
        case = {'all_procedures': ['OP-A', 'OP-A'], 'all_procedures_complete': True}
        sets = {'operations': {'OP-A', 'OP-B'}}
        self.assertFalse(evaluate_count(predicate, case, sets))
        self.assertTrue(evaluate_count(dict(predicate, count_mode='occurrences'), case, sets))
        self.assertTrue(evaluate_count(predicate, dict(case, all_procedures=['OP-A', 'OP-B']), sets))


if __name__ == '__main__':
    unittest.main()
