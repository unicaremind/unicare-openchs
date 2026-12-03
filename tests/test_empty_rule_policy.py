import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from empty_rule_policy import compile_defaults, validate_empty_policy
from drg_compiler import collect_sets, compile_drg
from drg_engine import group_drg, validate_plan
from compile_rules import compile_report


class EmptyRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = [json.loads(line) for line in (ROOT/'docs/rule-analysis/audit/rows.jsonl').read_text().splitlines()]
        cls.single = next(r for r in cls.rows if r['id'] == 'DRG:DRG:3')
        cls.policy = {'source_sha256': cls.single['source']['sha256'], 'status': 'draft',
                      'default_drg_rule_ids': [cls.single['id']]}
        cls.index = collect_sets(cls.rows)

    def test_opt_in_source_and_empty_cell_trace(self):
        self.assertEqual(compile_defaults(self.rows, [], None), ([], []))
        candidates, rejected = compile_defaults(self.rows, [], self.policy)
        self.assertEqual(rejected, [])
        c = candidates[0]
        self.assertEqual(c['ir']['action']['target'], 'AA19')
        self.assertEqual(c['source_map'], {'/when': ['C3']})
        self.assertIn('C3', c['ir']['source']['cells'])
        self.assertFalse(c['production_ready'])
        self.assertEqual(c['default_predecessor_rule_ids'], [])
        c['empty_rule_policy']['status'] = 'changed'
        self.assertEqual(self.policy['status'], 'draft')

    def test_invalid_bindings_and_sentinel_rejected(self):
        for change in [dict(status='approved'), dict(source_sha256='0'*64),
                       dict(default_drg_rule_ids=['missing']), dict(default_drg_rule_ids=['DRG:DRG:2']),
                       dict(default_drg_rule_ids=['DRG:ADRG:2']),
                       dict(default_drg_rule_ids=[self.single['id']]*2)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_defaults(self.rows, [], dict(self.policy, **change))

    def family(self):
        # Synthetic age predicate isolates default control flow from CC/MCC policy.
        first = copy.deepcopy(self.single)
        first['id'] = 'test:conditional'
        first['raw'].update(A='special', C='NL<18', F='1')
        last = copy.deepcopy(self.single)
        last['raw']['F'] = '2'
        mapping = {'source_sha256': self.policy['source_sha256'], 'status': 'draft',
                   'bindings': {'NL': {'field': 'age', 'unit': 'completed_years', 'reference_point': 'admission'}}}
        return first, last, compile_drg(first, self.index, demographic_mapping=mapping)

    def test_missing_predecessor_and_source_priority_guard(self):
        first, last, candidate = self.family()
        defaults, rejected = compile_defaults([first, last], [], self.policy)
        self.assertEqual(defaults, [])
        self.assertEqual(rejected[0]['rule_ids'], [first['id']])
        for priority in ['1', '0', 'bad']:
            bad = copy.deepcopy(last); bad['raw']['F'] = priority
            with self.assertRaises(ValueError):
                compile_defaults([first, bad], [candidate], self.policy)
        first['raw']['F'] = '3'
        with self.assertRaisesRegex(ValueError, 'last'):
            compile_defaults([first, last], [], self.policy)

    def test_compiled_default_unknown_block_and_previous_match(self):
        first, last, candidate = self.family()
        defaults, rejected = compile_defaults([first, last], [candidate], self.policy)
        self.assertEqual(rejected, [])
        self.assertEqual(defaults[0]['default_predecessor_rule_ids'], [first['id']])
        base = candidate['ir']
        mdc = dict(base, id='test:mdc', phase='mdc', parent=None,
                   when={'op':'literal','value':True}, action={'type':'candidate','target':'M'})
        adrg = dict(mdc, id='test:adrg', phase='adrg', parent='M', action={'type':'candidate','target':'AA1'})
        rules = [mdc, adrg, candidate['ir'], defaults[0]['ir']]
        plan = {'selection':'ordered_first_match','no_adrg_match':'stop',
                'default_drg_rule_ids': self.policy['default_drg_rule_ids'],
                'default_predecessor_rule_ids': {last['id']: [first['id']]}}
        with self.assertRaisesRegex(ValueError, 'predecessor'):
            validate_plan([mdc, adrg, defaults[0]['ir']], plan)
        for case, status, target in [({'age':17}, 'grouped', 'special'), ({'age':18}, 'grouped', 'AA19'),
                                      ({}, 'insufficient_data', None)]:
            result = group_drg(rules, case, {}, plan)
            self.assertEqual((result['status'], result['group']), (status, target))
            if not case:
                self.assertEqual(result['missing_paths'], ['/case/age'])
                self.assertEqual(next(e for e in result['trace'] if e['rule_id']==last['id'])['outcome'], 'skipped')

    def test_nonempty_and_predecessor_binding_rejected(self):
        first, last, candidate = self.family()
        last['raw']['C'] = '1'
        with self.assertRaisesRegex(ValueError, 'empty terminal'):
            compile_defaults([first,last], [candidate], self.policy)
        last['raw'].pop('C')
        candidate['ir']['parent'] = 'wrong'
        with self.assertRaisesRegex(ValueError, 'binding mismatch'):
            compile_defaults([first,last], [candidate], self.policy)

    def test_real_multichild_defaults_require_both_cc_predecessors(self):
        family = [r for r in self.rows if r['system']=='DRG' and r['source']['sheet']=='DRG' and r['raw'].get('D')=='BB2']
        candidates = [compile_drg(r, self.index) for r in family[:2]]
        policy = dict(self.policy, default_drg_rule_ids=['DRG:DRG:20'])
        defaults, rejected = compile_defaults(self.rows, candidates[:1], policy)
        self.assertEqual(defaults, [])
        self.assertEqual(rejected[0]['rule_ids'], ['DRG:DRG:19'])
        defaults, rejected = compile_defaults(self.rows, candidates, policy)
        self.assertEqual(rejected, [])
        self.assertEqual(defaults[0]['default_predecessor_rule_ids'], ['DRG:DRG:18', 'DRG:DRG:19'])

    def test_full_report_retains_source_blockers(self):
        report = compile_report(ROOT/'docs/rule-analysis/audit', empty_rule_policy=self.policy)
        self.assertEqual(report['default_drg_rule_ids'], self.policy['default_drg_rule_ids'])
        self.assertEqual(report['default_rejections'], [])
        self.assertEqual(sum(c['ir']['system']=='DRG' for c in report['lowered_candidates']), 600)
        self.assertFalse(report['production_ready'])
        self.assertGreater(report['blocker_count'], 0)
        self.assertTrue(any(r['id']==self.single['id'] for r in report['rejected_rows']))
