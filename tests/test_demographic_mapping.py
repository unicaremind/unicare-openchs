import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from demographic_mapping import validate_mapping
from drg_compiler import compile_drg, collect_sets
from compile_rules import compile_report
from runtime import evaluate, evaluate_rule, UNKNOWN


class DemographicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as f:
            rows = [json.loads(line) for line in f]
        cls.rows = rows
        cls.index = collect_sets(rows)
        cls.base = next(r for r in rows if r['system']=='DRG' and r['kind']=='rule' and r['raw'].get('A')=='AA1')
        cls.mapping = {'source_sha256': cls.base['source']['sha256'], 'status': 'draft', 'bindings': {
            'NL': {'field': 'age', 'unit': 'completed_years', 'reference_point': 'discharge'},
            'XSRTL': {'field': 'age_days', 'unit': 'days', 'reference_point': 'discharge'},
            'XSRTZ': {'field': 'birth_weight', 'unit': 'grams', 'reference_point': 'birth'},
            'XB': {'field': 'sex', 'values': {'1': 'male', '2': 'female'}},
        }}  # Test configuration only, not an approved mapping for official grouping.

    def compile(self, expression):
        row = copy.deepcopy(self.base)
        row['raw']['C'] = expression
        return compile_drg(row, self.index, self.mapping)

    def test_numeric_boundaries_and_reversed_comparisons(self):
        for expression, field, below, at, expected in [
            ('NL<18', 'age', 17, 18, (True, False)),
            ('29>XSRTL', 'age_days', 28, 29, (True, False)),
            ('XSRTZ>=1000', 'birth_weight', 999, 1000, (False, True)),
            ('NL!=18', 'age', 17, 18, (True, False)),
            ('NL=18', 'age', 17, 18, (False, True)),
        ]:
            candidate = self.compile(expression)
            with self.subTest(expression=expression):
                self.assertIs(evaluate(candidate['ir']['when'], {field: below}, {}), expected[0])
                self.assertIs(evaluate(candidate['ir']['when'], {field: at}, {}), expected[1])
                self.assertEqual(evaluate(candidate['ir']['when'], {}, {}), UNKNOWN)
                self.assertIn('demographic_mapping_review', candidate['remaining_requirements'])

    def test_sex_mapping_unknown_and_unmapped_code(self):
        candidate = self.compile('XB!=1')
        for value, expected in [('female', True), ('male', False), ('unknown', UNKNOWN), (None, UNKNOWN)]:
            self.assertEqual(evaluate(candidate['ir']['when'], {'sex': value}, {}), expected)
        self.assertIsNone(self.compile('XB=9'))
        self.assertIsNone(self.compile('XB>1'))

    def test_no_mapping_no_partial_ir_and_binding_validation(self):
        row = copy.deepcopy(self.base)
        row['raw']['C'] = 'ZYSS in OP_AA1 or NL<18'
        self.assertIsNone(compile_drg(row, self.index))
        self.assertIsNotNone(compile_drg(row, self.index, self.mapping))
        for key in ('hash', 'unit', 'status'):
            mapping = copy.deepcopy(self.mapping)
            if key == 'hash': mapping['source_sha256'] = '0'*64
            if key == 'unit': mapping['bindings']['NL']['unit'] = 'days'
            if key == 'status': mapping['status'] = 'approved'
            with self.subTest(key=key), self.assertRaises(ValueError):
                compile_drg(row, self.index, mapping)

    def test_official_mdc_neonatal_boundaries_and_source_binding(self):
        row = next(r for r in self.rows if r['id']=='DRG:MDC:4')
        candidate = compile_drg(row, self.index, self.mapping)
        self.assertIsNotNone(candidate)
        code = candidate['sets']['DI_PV1'][0]
        for days, expected in [(28, True), (29, True), (365, True), (366, False)]:
            case = {'age': 0, 'age_days': days, 'principal_diagnosis': code,
                    'principal_procedure': None, 'procedures_complete': True}
            self.assertIs(evaluate(candidate['ir']['when'], case, candidate['sets']), expected)
        self.assertEqual(len(candidate['demographic_mapping_sha256']), 64)
        self.assertFalse(candidate['production_ready'])
        case = {'age': 0, 'age_days': 28}
        self.assertEqual(evaluate_rule(candidate['ir'], case, candidate['sets'])['missing_paths'], [])

    def test_compiler_entry_and_mapping_hash_changes(self):
        row = copy.deepcopy(self.base)
        row['raw']['C'] = 'NL<18'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path/'rows.jsonl').write_text(json.dumps(row)+'\n')
            self.assertEqual(len(compile_report(path)['lowered_candidates']), 0)
            result = compile_report(path, demographic_mapping=self.mapping)
            self.assertEqual(len(result['lowered_candidates']), 1)
            changed = copy.deepcopy(self.mapping)
            changed['bindings']['NL']['reference_point'] = 'admission'
            other = compile_report(path, demographic_mapping=changed)
            self.assertNotEqual(result['lowered_candidates'][0]['demographic_mapping_sha256'],
                                other['lowered_candidates'][0]['demographic_mapping_sha256'])
