import copy
import json
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from drg_engine import group_drg, validate_plan, prepare_drg
from runtime import build_result

BASE = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
PLAN = {'selection': 'ordered_first_match', 'no_adrg_match': 'stop', 'default_drg_rule_ids': ['default']}


def rule(identifier, phase, parent, priority=1, when=None):
    return dict(BASE, id=identifier, phase=phase, parent=parent, priority=priority,
                when=when if when is not None else {'op': 'literal', 'value': True},
                action={'type': 'candidate', 'target': identifier})


def hierarchy():
    return [rule('M', 'mdc', None), rule('A', 'adrg', 'M'),
            rule('special', 'drg', 'A', when={'op': 'lt', 'field': 'age', 'value': 18}),
            rule('default', 'drg', 'A', priority=2)]


class DRGEngineTests(unittest.TestCase):
    def test_prepared_execution_matches_scan_and_owns_its_snapshot(self):
        rules, plan, sets = hierarchy(), copy.deepcopy(PLAN), {}
        cases = [{'age': 17}, {'age': 18}, {}]
        expected = [group_drg(rules, case, sets, plan) for case in cases]
        run = prepare_drg(rules, sets, plan)
        rules[0]['when']['value'] = False
        plan['default_drg_rule_ids'].clear()
        with patch('drg_engine.validate_plan', side_effect=AssertionError('must not revalidate')):
            with ThreadPoolExecutor(max_workers=3) as executor:
                actual = list(executor.map(run, cases))
            self.assertEqual(actual, expected)
            actual[0]['trace'][0]['source']['cells'].clear()
            self.assertEqual(run(cases[0]), expected[0])

    def test_prepare_rejects_invalid_plan_before_returning_executor(self):
        with self.assertRaises(ValueError):
            prepare_drg(hierarchy(), {}, dict(PLAN, default_drg_rule_ids=[]))

    def test_explicit_non_grouped_terminal_never_becomes_a_successful_group(self):
        for status in ('ambiguous', 'ungrouped'):
            plan = dict(PLAN, terminal_outcomes={'special': {'status': status, 'reason_code': 'SYNTHETIC_TERMINAL'}})
            result = group_drg(hierarchy(), {'age': 17}, {}, plan)
            self.assertEqual(result['status'], status)
            self.assertIsNone(result['group'])
            self.assertEqual(result['terminal_target'], 'special')
            self.assertEqual(result['candidates'], [])
            self.assertEqual(result['trace'][2]['outcome'], 'matched')
            package = {'system': 'DRG', 'rule_version': 'test', 'package_revision': 'synthetic', 'artifact_hash': '0'*64}
            payload = build_result(result, package)
            self.assertEqual(payload['details']['terminal_target'], 'special')
            Draft202012Validator(json.loads((ROOT/'schemas/group-result.schema.json').read_text())).validate(payload)
            # The status belongs to this rule only; it must not leak into siblings.
            self.assertEqual(group_drg(hierarchy(), {'age': 18}, {}, plan)['status'], 'grouped')

    def test_non_grouped_terminal_mapping_cannot_override_unknown_or_reference_parent(self):
        plan = dict(PLAN, terminal_outcomes={'special': {'status': 'ambiguous', 'reason_code': 'SYNTHETIC_TERMINAL'}})
        result = group_drg(hierarchy(), {}, {}, plan)
        self.assertEqual(result['status'], 'insufficient_data')
        self.assertNotIn('terminal_target', result)
        for target in ('M', 'A', 'not-present'):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, 'must reference a DRG rule'):
                validate_plan(hierarchy(), dict(PLAN, terminal_outcomes={target: plan['terminal_outcomes']['special']}))

    def test_conditional_terminal_and_default(self):
        for age, target in [(17, 'special'), (18, 'default')]:
            decision = group_drg(hierarchy(), {'age': age}, {}, PLAN)
            self.assertEqual(decision['group'], target)
            self.assertEqual(decision['hierarchy'], {'mdc': 'M', 'adrg': 'A'})
            self.assertEqual(decision['candidates'], [target])
            self.assertEqual(len(decision['trace']), 4)
        adult = group_drg(hierarchy(), {'age': 18}, {}, PLAN)
        self.assertEqual([e['outcome'] for e in adult['trace']], ['matched', 'matched', 'not_matched', 'matched'])

    def test_unknown_never_falls_into_default(self):
        decision = group_drg(hierarchy(), {}, {}, PLAN)
        self.assertEqual(decision['status'], 'insufficient_data')
        self.assertEqual(decision['missing_paths'], ['/case/age'])
        self.assertIsNone(decision['group'])
        event = next(e for e in decision['trace'] if e['rule_id'] == 'default')
        self.assertEqual(event['outcome'], 'skipped')
        self.assertIsNone(event['matched'])

    def test_mdc_fallback_is_explicit_and_never_skips_unknown_adrg(self):
        rules = hierarchy()
        rules[1]['when'] = {'op': 'eq', 'field': 'age', 'value': 10}
        rules += [rule('M2', 'mdc', None, 2), rule('A2', 'adrg', 'M2'), rule('D2', 'drg', 'A2')]
        plan = dict(PLAN, default_drg_rule_ids=['default', 'D2'])
        self.assertEqual(group_drg(rules, {'age': 20}, {}, plan)['reason_codes'], ['NO_ADRG_MATCH'])
        plan['no_adrg_match'] = 'continue_mdc'
        decision = group_drg(rules, {'age': 20}, {}, plan)
        self.assertEqual(decision['group'], 'D2')
        self.assertEqual(decision['hierarchy'], {'mdc': 'M2', 'adrg': 'A2'})
        self.assertEqual(group_drg(rules, {}, {}, plan)['reason_codes'], ['ADRG_UNKNOWN'])

    def test_mdc_unknown_and_no_terminal_do_not_report_intermediate_group(self):
        rules = hierarchy()
        rules[0]['when'] = {'op': 'eq', 'field': 'age', 'value': 10}
        self.assertEqual(group_drg(rules, {}, {}, PLAN)['reason_codes'], ['MDC_UNKNOWN'])
        plan = dict(PLAN, default_drg_rule_ids=[])
        result = group_drg(rules[:2], {'age': 10}, {}, plan)
        self.assertEqual(result['reason_codes'], ['NO_DRG_MATCH'])
        self.assertIsNone(result['group'])

    def test_invalid_parent_default_and_sibling_priority_rejected(self):
        for mutation in ('parent', 'priority', 'default_first', 'undeclared_default', 'wrong_system'):
            rules, plan = hierarchy(), copy.deepcopy(PLAN)
            if mutation == 'parent': rules[1]['parent'] = 'missing'
            if mutation == 'priority': rules[-1]['priority'] = 1
            if mutation == 'default_first': rules[-1]['priority'] = 0
            if mutation == 'undeclared_default': plan['default_drg_rule_ids'] = []
            if mutation == 'wrong_system': rules[0]['system'] = 'DIP'
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                validate_plan(rules, plan)

    def test_result_schema_repetition_and_input_not_mutated(self):
        rules, case = hierarchy(), {'age': 17}
        before = copy.deepcopy(rules)
        decision = group_drg(rules, case, {}, PLAN)
        self.assertEqual(decision, group_drg(rules, case, {}, PLAN))
        self.assertEqual(rules, before)
        package = {'system': 'DRG', 'rule_version': 'test', 'package_revision': 'synthetic', 'artifact_hash': '0'*64}
        result = build_result(decision, package)
        Draft202012Validator(json.loads((ROOT/'schemas/group-result.schema.json').read_text())).validate(result)
