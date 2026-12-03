import copy
import json
import sys
import unittest
import tempfile
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from drg_compiler import collect_sets, compile_drg
from runtime import evaluate, UNKNOWN
from build_draft_package import build


class DRGCompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            rows = [json.loads(line) for line in stream]
        cls.index = collect_sets(rows)
        cls.rules = [r for r in rows if r['system'] == 'DRG' and r['kind'] == 'rule']
        cls.aa1 = next(r for r in cls.rules if r['raw']['A'] == 'AA1')
        cls.aa1_members = [r for r in rows if r['source']['sheet'] == '集合' and r['raw'].get('A') == 'OP_AA1']

    def test_source_aa1_real_members_and_missing_data(self):
        output = compile_drg(self.aa1, self.index)
        self.assertEqual(output['ir']['parent'], 'MDCA')
        self.assertEqual(output['ir']['phase'], 'adrg')
        self.assertEqual(output['ir']['priority'], 1)
        self.assertEqual(output['source_map']['/when'], ['C3'])
        members = output['sets']['OP_AA1']
        self.assertTrue(members)
        for code in members:
            self.assertIs(evaluate(output['ir']['when'], {'principal_procedure': code}, output['sets']), True)
        self.assertIs(evaluate(output['ir']['when'], {'principal_procedure': 'synthetic-outside'}, output['sets']), False)
        self.assertEqual(evaluate(output['ir']['when'], {}, output['sets']), UNKNOWN)
        self.assertEqual(output['set_sources']['OP_AA1']['sha256'], self.aa1['source']['sha256'])

    def test_boolean_and_negative_membership_preserve_meaning(self):
        row = copy.deepcopy(self.aa1)
        row['raw']['C'] = 'ZYSS in OP_AA1 and not (ZYSS not in OP_AA1)'
        result = compile_drg(row, self.index)
        code = result['sets']['OP_AA1'][0]
        self.assertIs(evaluate(result['ir']['when'], {'principal_procedure': code}, result['sets']), True)
        self.assertIs(evaluate(result['ir']['when'], {'principal_procedure': 'outside'}, result['sets']), False)
        self.assertEqual(evaluate(result['ir']['when'], {}, result['sets']), UNKNOWN)

    def test_rejects_partial_lowering_missing_set_wrong_type_and_unresolved_rules(self):
        for expression in ['', '1', 'QTZD in MCC', 'NL<18', 'ZYSS in UNKNOWN_SET',
                           'ZYZD in OP_AA1', 'ZYSS in OP_AA1 or NL<18',
                           'length(OP_AA1 ∩ {ZYSS, QTSS})>=2']:
            row = copy.deepcopy(self.aa1)
            row['raw']['C'] = expression
            self.assertIsNone(compile_drg(row, self.index), expression)
        row = copy.deepcopy(self.aa1)
        row['source']['sha256'] = '0'*64
        self.assertIsNone(compile_drg(row, self.index))

    def test_all_emitted_rules_match_ir_schema_and_bind_sets(self):
        validator = Draft202012Validator(json.loads((ROOT/'schemas/rule-ir.schema.json').read_text()))
        emitted = [c for r in self.rules if (c := compile_drg(r, self.index)) is not None]
        self.assertGreater(len(emitted), 100)
        for candidate in emitted:
            validator.validate(candidate['ir'])
            self.assertTrue(candidate['sets'] or candidate['required_fact_providers'])
            self.assertFalse(candidate['production_ready'])
            self.assertNotEqual(candidate['ir']['when']['op'], 'literal')

    def test_draft_builder_exports_real_predicate_and_matching_sets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path/'rows.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in [self.aa1] + self.aa1_members))
            report = build(path, path/'output')
            self.assertEqual(report['rules_by_system'], {'DRG': 1, 'DIP': 0})
            rule = json.loads((path/'output/rules.jsonl').read_text())
            self.assertEqual(rule['when']['op'], 'in_set')
            sets = json.loads((path/'output/sets.json').read_text())
            self.assertIs(evaluate(rule['when'], {'principal_procedure': sets['OP_AA1'][0]}, sets), True)
            self.assertFalse(report['production_ready'])
    def test_cc_union_requires_policy_and_preserves_three_valued_logic(self):
        row = copy.deepcopy(next(r for r in self.rules if r['raw']['A'] == 'EN13'))
        policy = {'source_sha256': row['source']['sha256'], 'status': 'draft',
                  'list_quantifier': 'any', 'field_collection': 'union', 'set_collection': 'union'}
        self.assertIsNone(compile_drg(row, self.index))
        result = compile_drg(row, self.index, list_policy=policy)
        self.assertEqual(result['required_fact_providers'], ['drg.cc_mcc'])
        self.assertEqual(result['list_policy'], policy)
        for cc, mcc, expected in [(False, False, False), (True, False, True),
                                  (False, True, True), (True, True, True), (None, False, UNKNOWN),
                                  (None, True, True)]:
            self.assertEqual(evaluate(result['ir']['when'], {'drg.cc': cc, 'drg.mcc': mcc}, {}), expected)
        row['raw']['C'] = 'QTZD not in {MCC, CC}'
        negative = compile_drg(row, self.index, list_policy=policy)
        self.assertIs(evaluate(negative['ir']['when'], {'drg.cc': False, 'drg.mcc': False}, {}), True)
        self.assertEqual(evaluate(negative['ir']['when'], {}, {}), UNKNOWN)
        row['raw']['C'] = 'QTZD in {MCC, DI_E00}'
        self.assertIsNone(compile_drg(row, self.index, list_policy=policy))
