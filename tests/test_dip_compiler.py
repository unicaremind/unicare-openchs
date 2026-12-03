import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from dip_compiler import compile_early
from compile_rules import compile_report
from runtime import evaluate, group_rules, UNKNOWN


class EarlyCompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {}
        with (ROOT / 'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            for line in stream:
                row = json.loads(line)
                if row['source']['sheet'] == '一、先期分组':
                    cls.rows[row['source']['row']] = row

    def test_each_alternative_matches_and_unrelated_does_not(self):
        for number in (10, 11, 12, 13):
            output = compile_early(self.rows[number])
            sets = {k: set(v) for k, v in output['sets'].items()}
            for code in self.rows[number]['raw']['F'].split('|'):
                self.assertIs(evaluate(output['ir']['when'], {'principal_procedure': code}, sets), True)
            self.assertIs(evaluate(output['ir']['when'], {'principal_procedure': 'unrelated'}, sets), False)
            self.assertEqual(evaluate(output['ir']['when'], {}, sets), UNKNOWN)
            self.assertFalse(output['production_ready'])

    def test_note_changes_scope_and_is_traced(self):
        output = compile_early(self.rows[14])
        self.assertEqual(output['interpretation']['scope'], 'all_procedures')
        self.assertIn('H14', output['source_map']['/when/args/1'])
        self.assertIs(evaluate(output['ir']['when'], {'all_procedures': ['39.6500x001']}, output['sets']), True)
        self.assertEqual(evaluate(output['ir']['when'], {'all_procedures': [], 'all_procedures_complete': False}, output['sets']), UNKNOWN)

    def test_unsupported_semantics_are_not_dropped(self):
        for field, text in [('H', '额外条件'), ('D', 'P07'), ('F', '39.6500+39.6500x001|33.5100')]:
            row = copy.deepcopy(self.rows[14])
            row['raw'][field] = text
            self.assertIsNone(compile_early(row))

    def test_joint_procedures_require_both_distinct_codes(self):
        output = compile_early(self.rows[16])
        self.assertEqual(output['interpretation']['procedure'], 'all_codes_required')
        self.assertEqual(output['source_map']['/when/args/1'], ['F16', 'H16'])
        a, b = '96.7201', '39.9500x007'
        for items, complete, expected in [
            ([a, b], True, True), ([b, a], True, True), ([a, b], False, True),
            ([a], True, False), ([b], True, False), ([a, a], True, False),
            ([], True, False), ([a], False, UNKNOWN), ([], False, UNKNOWN),
        ]:
            with self.subTest(items=items, complete=complete):
                self.assertEqual(evaluate(output['ir']['when'], {
                    'all_procedures': items, 'all_procedures_complete': complete,
                }, output['sets']), expected)

    def test_joint_rule_requires_matching_note(self):
        for note in ('', '手术操作中包含96.7201或39.9500x007，不限定为主要手术操作',
                     '手术操作中须同时包含96.7201和其他编码，不限定为主要手术操作'):
            row = copy.deepcopy(self.rows[16])
            row['raw']['H'] = note
            self.assertIsNone(compile_early(row))

    def test_joint_and_single_rule_overlap_is_not_first_match(self):
        joint, single = [compile_early(self.rows[n]) for n in (16, 17)]
        rules = [joint['ir'], single['ir']]
        sets = {**joint['sets'], **single['sets']}
        both = group_rules(rules, {'all_procedures': ['96.7201', '39.9500x007'],
                                   'all_procedures_complete': True}, sets)
        self.assertEqual(both['status'], 'ambiguous')
        self.assertEqual(len(both['candidates']), 2)
        incomplete = group_rules(rules, {'all_procedures': ['96.7201'],
                                         'all_procedures_complete': False}, sets)
        self.assertEqual(incomplete['status'], 'insufficient_data')
        complete = group_rules(rules, {'all_procedures': ['96.7201'],
                                       'all_procedures_complete': True}, sets)
        self.assertEqual(complete['group'], single['ir']['action']['target'])

    def test_joint_ir_passes_schema_through_compiler(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path/'rows.jsonl').write_text(json.dumps(self.rows[16])+'\n')
            report = compile_report(path)
            self.assertEqual(report['lowered_candidates'][0]['ir']['when']['args'][1]['op'], 'all_codes_present')
            self.assertFalse(report['production_ready'])

    def test_report_contains_real_ir_without_clearing_blockers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path/'rows.jsonl').write_text(json.dumps(self.rows[14])+'\n')
            report = compile_report(path)
            self.assertEqual(len(report['lowered_candidates']), 1)
            self.assertEqual(len(report['rejected_rows']), 1)
            self.assertGreater(report['blocker_count'], 0)
            self.assertFalse(report['production_ready'])
