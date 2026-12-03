import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from rule_syntax import DRGParser, SyntaxFailure, dip_expression, symbols, typecheck
from audit_rules import audit_workbook


class SyntaxTests(unittest.TestCase):
    def test_intersection_count(self):
        ast = DRGParser('length(OP_IC2 ∩ {ZYSS, QTSS})>=2 and ZYSS in OP_IC2').parse()
        self.assertEqual(typecheck(ast, {'OP_IC2': 'OP'}), 'boolean')
        self.assertEqual(symbols(ast), {'OP_IC2', 'ZYSS', 'QTSS'})
        self.assertEqual(ast['args'][0]['left']['op'], 'length')

    def test_boolean_precedence_and_case(self):
        ast = DRGParser('NL=0 OR NL=1 and NL<6').parse()
        self.assertEqual(ast['op'], 'or')
        self.assertEqual(ast['args'][1]['op'], 'and')

    def test_no_execution_or_partial_parse(self):
        for source in ['__import__("os")', 'NL=1 trailing', 'NL>=', 'length(ZYSS)>=2']:
            with self.subTest(source=source), self.assertRaises(SyntaxFailure):
                typecheck(DRGParser(source).parse(), {})

    def test_wrong_set_type(self):
        with self.assertRaises(SyntaxFailure):
            typecheck(DRGParser('ZYZD in OP_A').parse(), {'OP_A': 'OP'})

    def test_literal_is_not_implicitly_executed(self):
        self.assertEqual(DRGParser('1').parse(), {'op': 'source_boolean_literal', 'value': 1})

    def test_excel_escape_and_case(self):
        a = DRGParser('NL=0_x000D_\nOR NL=1').parse()
        b = DRGParser('NL=0 or NL=1').parse()
        self.assertEqual(a, b)

    def test_diagnosis_markers_are_not_operators(self):
        self.assertEqual(dip_expression('M47.0+', 'DI')['op'], 'code')
        self.assertEqual(dip_expression('M47.000+G99.2*', 'DI')['op'], 'paired_diagnosis')

    def test_range_not_lexical_expansion(self):
        self.assertEqual(dip_expression('C00-C75', 'DI'), {'op': 'range', 'bounds': ['C00', 'C75'], 'kind': 'DI'})

    def test_mixed_procedure_precedence_rejected(self):
        with self.assertRaises(SyntaxFailure):
            dip_expression('25.5905+40.3x00x005|40.5901', 'OP')
        self.assertEqual(dip_expression('96.7201+39.9500x007', 'OP')['op'], 'conjunction')
        with self.assertRaises(SyntaxFailure):
            dip_expression('96.7201|', 'OP')


class WorkbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inventory = json.loads((ROOT / 'docs/rule-analysis/inventory.json').read_text())
        cls.rows = [r for w in cls.inventory for r in audit_workbook(w)]
        cls.by_id = {r['id']: r for r in cls.rows}

    def test_every_source_row_accounted_for_once(self):
        self.assertEqual(len(self.rows), sum(s['nonempty_rows'] for w in self.inventory for s in w['sheets']))
        self.assertEqual(len(self.by_id), len(self.rows))
        self.assertEqual(len(self.rows), 151411)

    def test_second_header_and_neonatal_fields(self):
        self.assertEqual(self.by_id['DIP:一、先期分组:19']['kind'], 'section_header')
        neonatal = self.by_id['DIP:一、先期分组:20']
        self.assertEqual(neonatal['components']['F']['field'], 'age_days')
        self.assertEqual(neonatal['components']['G']['bounds'], [0, 999])
        self.assertNotIn('principal_procedure', neonatal['required_fields'])

    def test_no_exclusion_marker_not_missing_reference(self):
        row = self.by_id['DRG:CC:7906']
        self.assertEqual(row['references'], [])
        self.assertIn('S_NO_EXCLUSION', [d['code'] for d in row['diagnostics']])
        self.assertNotIn('E_CC_REF', [d['code'] for d in row['diagnostics']])

    def test_source_errors_are_explicit(self):
        mixed = [d for r in self.rows for d in r['diagnostics'] if d['code'] == 'E_MIXED_PRECEDENCE']
        self.assertEqual(len(mixed), 23)
        self.assertTrue(all(d['cell'] for d in mixed))
        self.assertFalse(any(r['production_ready'] for r in self.rows))

    def test_drg_nonempty_rules_parse(self):
        rows = [r for r in self.rows if r['system'] == 'DRG' and r['kind'] == 'rule' and r['raw'].get('C')]
        self.assertTrue(rows)
        self.assertTrue(all(r['syntax_status'] == 'parsed' for r in rows))
        self.assertFalse(any(d['severity'] == 'error' for r in rows for d in r['diagnostics']))

    def test_dip_action_categories(self):
        actions = {r['components']['C']['action'] for r in self.rows
                   if r['source']['sheet'] == '五、不纳入分组的主要手术操作' and r['kind'] == 'eligibility_rule'}
        self.assertEqual(actions, {'conservative_view', 'invalid_principal_procedure', 'conditional_principal_procedure'})


if __name__ == '__main__':
    unittest.main()
