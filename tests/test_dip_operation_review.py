"""Review references are source evidence, never approved grouping actions."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from dip_audit_io import read_audit_rows
from dip_conservative import SHEET
from dip_mixed_expression import row_hash
from dip_table_compiler import is_table_row
from profile_dip_operation_review import (operation_tokens, study_rows, profile, add_supplemental_review,
                                          verify_early_rows, EARLY_SHEET, SUPPLEMENTAL_COLUMNS)


class OperationReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows, _ = read_audit_rows(ROOT/'docs/rule-analysis/audit/rows.jsonl',
                                 lambda row: is_table_row(row) or row['source']['sheet'] == SHEET
                                 or row['source']['sheet'] in SUPPLEMENTAL_COLUMNS)
        cls.operations = [row for row in rows if row['source']['sheet'] == SHEET]
        cls.bx20 = next(row for row in rows if is_table_row(row) and row['raw']['A']+row['raw']['B'] == 'BX20')
        cls.jc1876 = next(row for row in rows if is_table_row(row) and row['raw']['A']+row['raw']['B'] == 'JC1876')
        cls.supplemental = [row for row in rows if row['source']['sheet'] in SUPPLEMENTAL_COLUMNS]
        cls.policy = json.loads((ROOT/'docs/rule-analysis/dip-related-blank-policy.draft.json').read_text())
        cls.policy['principal_blank'] = 'conservative_treatment'

    def test_all_94_reviews_remain_pending_even_without_core_references(self):
        report = study_rows([self.bx20], self.operations, self.policy)
        self.assertEqual(report['review_rows'], 94)
        self.assertEqual(report['action_counts'], {'conditional_principal': 7, 'restricted_principal': 87})
        self.assertEqual(report['reference_pairs'], 3)
        self.assertEqual(report['rows_without_lexical_reference'], 91)
        review = next(row for row in report['reviews'] if row['code'] == '44.1300x001')
        ref = review['references'][0]
        self.assertEqual(ref['cell'], 'E'+str(self.bx20['source']['row']))
        self.assertEqual(ref['field'], 'principal_procedure')
        self.assertEqual(ref['core']['source_row_sha256'], row_hash(self.bx20['raw']))
        self.assertEqual(ref['core']['raw'], self.bx20['raw'])
        self.assertFalse(ref['clinical_match_established'])
        for row in report['reviews']:
            self.assertEqual(row['status'], 'pending_business_review')
            self.assertFalse(row['approved'])
            self.assertFalse(row['action_applied'])
        self.assertFalse(report['production_ready'])
        self.assertEqual(report['independent_golden_cases'], 0)

    def test_rejected_mixed_row_still_retains_related_references(self):
        row = copy.deepcopy(self.bx20)
        # Synthetic expression tests reference inventory, not official semantics.
        row['raw']['G'] = '00.3101+00.0100|44.1300x001'
        original = copy.deepcopy(row)
        report = study_rows([row], self.operations, self.policy)
        self.assertEqual(report['lowering_counts'], {'E_MIXED_PRECEDENCE': 1})
        review = next(item for item in report['reviews'] if item['code'] == '44.1300x001')
        self.assertEqual(len(review['references']), 2)
        self.assertEqual({ref['field'] for ref in review['references']},
                         {'principal_procedure', self.policy['related_scope']})
        self.assertTrue(all(ref['lowering'] == 'E_MIXED_PRECEDENCE' for ref in review['references']))
        self.assertEqual(row, original)

    def test_exact_tokens_no_prefix_matching_or_precedence(self):
        self.assertEqual(operation_tokens('44.1300x0011|00.3101+00.3101'), {'44.1300x0011', '00.3101'})
        self.assertNotIn('44.1300x001', operation_tokens('44.1300x0011'))
        self.assertEqual(operation_tokens('  '), set())
        for value in ('44.1300x001||00.3101', '44.1300x001;', '(00.3101)', 123, 'x'*8193):
            with self.subTest(value=str(value)[:30]), self.assertRaises(ValueError):
                operation_tokens(value)
        with patch('profile_dip_operation_review.MAX_OPERANDS', 1), self.assertRaises(ValueError):
            operation_tokens('00.3101|44.1300x001')

    def test_source_duplicate_and_budget_failures(self):
        bad = copy.deepcopy(self.bx20);bad['source']['sha256'] = 'f'*64
        for core in ([bad], [self.bx20, self.bx20]):
            with self.assertRaisesRegex(ValueError, 'core row/source'):
                study_rows(core, self.operations, self.policy)
        with patch('profile_dip_operation_review.MAX_CORE_ROWS', 0), self.assertRaisesRegex(ValueError, 'core row limit'):
            study_rows([self.bx20], self.operations, self.policy)
        with patch('profile_dip_operation_review.MAX_REFERENCE_PAIRS', 2), self.assertRaisesRegex(ValueError, 'reference pair limit'):
            study_rows([self.bx20], self.operations, self.policy)

    def test_different_workbook_snapshots_do_not_produce_report(self):
        with patch('profile_dip_operation_review.read_policy', return_value=(self.policy, 'policy-hash')), \
             patch('profile_dip_operation_review.read_audit_rows', return_value=([self.bx20]+self.operations, 'audit-hash')), \
             patch('profile_dip_operation_review.verify_source_rows', return_value=self.policy['source_sha256']), \
             patch('profile_dip_operation_review._verify_rows', return_value=(self.operations, 'f'*64)), \
             patch('profile_dip_operation_review.study_rows', side_effect=AssertionError('must not analyze')):
            with self.assertRaisesRegex(ValueError, 'changed between verification snapshots'):
                profile(Path('synthetic.xlsx'), Path('audit.jsonl'), Path('policy.json'))

    def test_unsupported_syntax_does_not_silently_omit_reference(self):
        row = copy.deepcopy(self.bx20);row['raw']['G'] = '00.3101?'
        with self.assertRaisesRegex(ValueError, 'expression unsupported'):
            study_rows([row], self.operations, self.policy)

    def test_reference_evidence_does_not_alias_inputs_or_other_review_entries(self):
        core = copy.deepcopy(self.bx20)
        report = study_rows([core], self.operations, self.policy)
        references = [ref for row in report['reviews'] for ref in row['references']]
        self.assertEqual(len(references), 3)
        original = copy.deepcopy(core)
        references[0]['core']['raw']['C'] = 'changed-report'
        references[0]['core']['source']['cells'].clear()
        self.assertEqual(core, original)
        self.assertEqual(references[1]['core']['raw'], original['raw'])
        self.assertEqual(references[1]['core']['source'], original['source'])
        core['raw']['E'] = 'changed-input'
        self.assertEqual(references[1]['core']['raw'], original['raw'])

    def test_reordered_verified_rows_produce_identical_report_bytes(self):
        core = [self.bx20, self.jc1876]
        first = study_rows(core, self.operations, self.policy)
        second = study_rows(list(reversed(core)), list(reversed(self.operations)), self.policy)
        self.assertEqual(json.dumps(first, ensure_ascii=False, indent=2),
                         json.dumps(second, ensure_ascii=False, indent=2))

    def test_unreferenced_input_rows_are_bound_in_report_hashes(self):
        core = [self.bx20, copy.deepcopy(self.jc1876)]
        first = study_rows(core, self.operations, self.policy)
        # JC1876 has no restricted/conditional token references. Its name cell
        # must still be bound as part of the complete verified core scan.
        core[1]['raw']['D'] += ' synthetic-change'
        second = study_rows(core, self.operations, self.policy)
        self.assertEqual(first['reviews'], second['reviews'])
        self.assertNotEqual(first['core_rows_sha256'], second['core_rows_sha256'])
        self.assertEqual(first['operation_data_sha256'], second['operation_data_sha256'])
        operations = copy.deepcopy(self.operations)
        conservative = next(row for row in operations if row['raw'].get('C') == '按保守治疗入组')
        conservative['raw']['B'] += ' synthetic-change'
        third = study_rows([self.bx20, self.jc1876], operations, self.policy)
        self.assertEqual(first['reviews'], third['reviews'])
        self.assertEqual(first['core_rows_sha256'], third['core_rows_sha256'])
        self.assertNotEqual(first['operation_data_sha256'], third['operation_data_sha256'])

    def test_real_supplemental_scope_has_no_references_and_retains_neonatal_rows(self):
        report = study_rows([self.bx20], self.operations, self.policy)
        add_supplemental_review(report, self.supplemental, self.policy['source_sha256'])
        scan = report['supplemental_scan']
        self.assertEqual(scan['rule_rows'], 259)
        self.assertEqual(scan['reference_pairs'], 0)
        self.assertEqual(scan['counts_by_sheet'][EARLY_SHEET], 19)
        neonatal = [row for row in scan['scans'] if row['disposition'] == 'recognized_neonatal_demographics']
        self.assertEqual(len(neonatal), 4)
        self.assertTrue(all(row['columns_scanned'] == [] for row in neonatal))
        second = study_rows([self.bx20], self.operations, self.policy)
        add_supplemental_review(second, list(reversed(self.supplemental)), self.policy['source_sha256'])
        self.assertEqual(report, second)

    def test_supplemental_reference_is_inventory_only_and_isolated(self):
        row = copy.deepcopy(next(row for row in self.supplemental
                                 if row['source']['sheet'] == EARLY_SHEET and row['kind'] == 'rule'))
        row['raw']['F'] = '00.3101'
        report = study_rows([self.bx20], self.operations, self.policy)
        add_supplemental_review(report, [row], self.policy['source_sha256'])
        review = next(item for item in report['reviews'] if item['code'] == '00.3101')
        ref = review['supplemental_references'][0]
        self.assertEqual(ref['lowering'], 'inventory_only')
        self.assertIsNone(ref['field'])
        self.assertFalse(ref['clinical_match_established'])
        ref['source_row']['raw']['F'] = 'changed'
        self.assertEqual(row['raw']['F'], '00.3101')
        self.assertEqual(report['supplemental_scan']['scans'][0]['source_row']['raw']['F'], '00.3101')
        self.assertFalse(review['approved'])

    def test_supplemental_failure_does_not_partially_update_report(self):
        row = copy.deepcopy(next(row for row in self.supplemental
                                 if row['source']['sheet'] == EARLY_SHEET and row['kind'] == 'rule'))
        bad = copy.deepcopy(row);bad['raw']['F'] = 'unsupported?'
        hidden = copy.deepcopy(row);hidden['kind'] = 'header'
        wrong_source = copy.deepcopy(row);wrong_source['source']['sha256'] = 'f'*64
        neonatal = copy.deepcopy(next(row for row in self.supplemental
                                     if row['source']['sheet'] == EARLY_SHEET and row['raw'].get('D') == 'P07'))
        neonatal['raw']['F'] = '<unknown天'
        for rows in ([bad], [hidden], [wrong_source], [row,row], [neonatal]):
            report = study_rows([self.bx20], self.operations, self.policy)
            original = copy.deepcopy(report)
            with self.assertRaises(ValueError):
                add_supplemental_review(report, rows, self.policy['source_sha256'])
            self.assertEqual(report, original)
        with patch('profile_dip_operation_review.MAX_SUPPLEMENTAL_ROWS', 0), self.assertRaises(ValueError):
            add_supplemental_review(report, [row], self.policy['source_sha256'])
        row['raw']['F'] = '00.3101'
        with patch('profile_dip_operation_review.MAX_REFERENCE_PAIRS', 3), self.assertRaises(ValueError):
            add_supplemental_review(report, [row], self.policy['source_sha256'])

    def test_early_verification_requires_exact_complete_sheet(self):
        early = [row for row in self.supplemental if row['source']['sheet'] == EARLY_SHEET]
        workbook = Path(early[0]['source']['workbook'])
        def inspect(path, output):
            cells = [{'sheet': EARLY_SHEET, 'cell': f'{column}{row["source"]["row"]}', 'value': value}
                     for row in early for column,value in row['raw'].items()]
            (output/(path.stem+'.cells.jsonl')).write_text(''.join(json.dumps(cell)+'\n' for cell in cells))
            return {'sha256': self.policy['source_sha256']}
        changed = copy.deepcopy(early);changed[4]['raw']['F'] = '00.3101'
        with patch('profile_dip_operation_review.inspect_source_isolated', side_effect=inspect):
            verify_early_rows(workbook, early, self.policy['source_sha256'])
            for rows in (early[:-1], early+[early[0]], changed):
                with self.assertRaises(ValueError):
                    verify_early_rows(workbook, rows, self.policy['source_sha256'])
            with self.assertRaisesRegex(ValueError, 'snapshot mismatch'):
                verify_early_rows(workbook, early, 'f'*64)


if __name__ == '__main__':
    unittest.main()
