"""Typed code predicates reject namespace confusion even with identical strings."""
import json
from pathlib import Path
import sys
import unittest

from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from code_dictionary import check_dictionary_refs
from drg_engine import group_drg
from runtime import evaluate, UNKNOWN


class DictionaryPredicateTypesTests(unittest.TestCase):
    def setUp(self):
        self.dictionaries = {name: {'code_system': 'synthetic', 'version': 'test',
                                   'closures': {'ROOT': ['ROOT', 'same-code']}}
                             for name in ('diagnosis', 'procedure')}
        self.rule = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        self.validator = Draft202012Validator(json.loads((ROOT/'schemas/rule-ir.schema.json').read_text()))

    def test_every_code_field_has_exactly_one_namespace(self):
        for namespace, fields in [('diagnosis', ['principal_diagnosis', 'secondary_diagnoses', 'all_diagnoses']),
                                   ('procedure', ['principal_procedure', 'secondary_procedures', 'all_procedures'])]:
            for field in fields:
                expr = {'op': 'code_descendant_of', 'field': field, 'dictionary': namespace, 'code': 'ROOT'}
                value = 'same-code' if field.startswith('principal_') else ['same-code']
                with self.subTest(field=field):
                    self.validator.validate(dict(self.rule, when=expr))
                    self.assertIs(evaluate(expr, {field: value}, {}, self.dictionaries), True)
                    wrong = dict(expr, dictionary='procedure' if namespace == 'diagnosis' else 'diagnosis')
                    self.assertFalse(self.validator.is_valid(dict(self.rule, when=wrong)))
                    for case in ({}, {field: value}):
                        with self.assertRaisesRegex(ValueError, 'namespace does not match'):
                            evaluate({'op': 'not', 'arg': wrong}, case, {}, self.dictionaries)
                    with self.assertRaisesRegex(ValueError, 'namespace does not match'):
                        check_dictionary_refs({'op': 'all', 'args': [wrong]}, self.dictionaries)

    def test_non_code_fields_fail_before_unknown_or_negative_results(self):
        for field in ('age', 'age_days', 'birth_weight', 'sex', 'drg.cc', 'drg.mcc'):
            expr = {'op': 'code_descendant_of', 'field': field, 'dictionary': 'diagnosis', 'code': 'ROOT'}
            with self.subTest(field=field):
                self.assertFalse(self.validator.is_valid(dict(self.rule, when=expr)))
                with self.assertRaisesRegex(ValueError, 'namespace does not match'):
                    evaluate(expr, {}, {}, self.dictionaries)

    def test_drg_plan_rejects_cross_namespace_before_execution(self):
        expr = {'op': 'code_descendant_of', 'field': 'principal_diagnosis',
                'dictionary': 'procedure', 'code': 'ROOT'}
        rules = [dict(self.rule, id='M', phase='mdc', parent=None, when=expr)]
        with self.assertRaises(ValidationError):
            group_drg(rules, {'principal_diagnosis': 'same-code'}, {},
                      {'selection': 'ordered_first_match', 'no_adrg_match': 'stop',
                       'default_drg_rule_ids': []}, self.dictionaries)

    def test_valid_partial_list_retains_three_valued_semantics(self):
        expr = {'op': 'code_descendant_of', 'field': 'all_diagnoses', 'dictionary': 'diagnosis', 'code': 'ROOT'}
        self.assertEqual(evaluate(expr, {'all_diagnoses': [], 'all_diagnoses_complete': False},
                                  {}, self.dictionaries), UNKNOWN)
        self.assertIs(evaluate(expr, {'all_diagnoses': [], 'all_diagnoses_complete': True},
                               {}, self.dictionaries), False)

    def test_membership_operators_require_scalar_or_list_code_fields(self):
        scalar = ['principal_diagnosis', 'principal_procedure']
        lists = ['secondary_diagnoses', 'all_diagnoses', 'secondary_procedures', 'all_procedures']
        other = ['age', 'age_days', 'birth_weight', 'sex', 'drg.cc', 'drg.mcc']
        for op in ('in_set', 'any_in_set', 'all_codes_present'):
            for field in scalar + lists + other:
                expr = dict(op=op, field=field, **({'codes': ['same-code']} if op == 'all_codes_present' else {'set': 'codes'}))
                valid = field in (scalar if op == 'in_set' else lists)
                with self.subTest(op=op, field=field):
                    self.assertEqual(self.validator.is_valid(dict(self.rule, when=expr)), valid)
                    if not valid:
                        with self.assertRaisesRegex(ValueError, 'field type'):
                            evaluate({'op': 'not', 'arg': expr}, {}, {'codes': {'same-code'}})
                    else:
                        value = 'same-code' if op == 'in_set' else ['same-code']
                        self.assertIs(evaluate(expr, {field: value}, {'codes': {'same-code'}}), True)
                        self.assertEqual(evaluate(expr, {}, {'codes': {'same-code'}}), UNKNOWN)

    def test_list_membership_uses_exact_codes_and_preserves_partial_unknown(self):
        for op in ('any_in_set', 'all_codes_present'):
            expr = dict(op=op, field='all_procedures', **({'codes': ['P']} if op == 'all_codes_present' else {'set': 'codes'}))
            for complete, expected in [(True, False), (False, UNKNOWN)]:
                with self.subTest(op=op, complete=complete):
                    self.assertEqual(evaluate(expr, {'all_procedures': ['P.long'],
                        'all_procedures_complete': complete}, {'codes': {'P'}}), expected)

    def test_comparison_constants_follow_field_types(self):
        invalid = [('eq', 'age', True), ('gte', 'age', '70'), ('eq', 'drg.cc', 1),
                   ('eq', 'drg.mcc', 'true'), ('lt', 'sex', 'male'),
                   ('gt', 'principal_diagnosis', 'A00'), ('eq', 'all_diagnoses', 'A00'),
                   ('eq', 'sex', 'unknown'), ('eq', 'principal_procedure', 1)]
        for op, field, value in invalid:
            expr = {'op': op, 'field': field, 'value': value}
            with self.subTest(expr=expr):
                self.assertFalse(self.validator.is_valid(dict(self.rule, when=expr)))
                with self.assertRaises(ValueError):
                    evaluate({'op': 'not', 'arg': expr}, {}, {})

    def test_direct_comparisons_do_not_coerce_boolean_and_number(self):
        for field, constant, invalid in [('age', 1, True), ('drg.cc', True, 1),
                                          ('drg.mcc', False, 0), ('age', 70, '70')]:
            with self.subTest(field=field, value=invalid), self.assertRaisesRegex(ValueError, 'field type'):
                evaluate({'op': 'eq', 'field': field, 'value': constant}, {field: invalid}, {})
        for value in (float('nan'), float('inf'), -float('inf')):
            with self.assertRaisesRegex(ValueError, 'field type'):
                evaluate({'op': 'gte', 'field': 'age', 'value': value}, {}, {})

    def test_valid_comparison_thresholds_and_unknown_are_preserved(self):
        for op, expected in [('eq', True), ('lt', False), ('lte', True), ('gt', False), ('gte', True)]:
            expr = {'op': op, 'field': 'age', 'value': 70}
            self.validator.validate(dict(self.rule, when=expr))
            self.assertIs(evaluate(expr, {'age': 70}, {}), expected)
            self.assertEqual(evaluate(expr, {'age': None}, {}), UNKNOWN)
        self.assertIs(evaluate({'op': 'lt', 'field': 'age', 'value': 70.5}, {'age': 70}, {}), True)
        self.assertIs(evaluate({'op': 'eq', 'field': 'drg.cc', 'value': False}, {'drg.cc': False}, {}), True)
        self.assertEqual(evaluate({'op': 'eq', 'field': 'sex', 'value': 'male'}, {'sex': 'unknown'}, {}), UNKNOWN)
