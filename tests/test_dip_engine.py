import copy
import json
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from dip_engine import group_dip, dominance_graph
from validate_profile import validate as validate_profile


def rule(name, when, phase='early', target=None):
    item = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
    item.update(id=name, system='DIP', phase=phase, parent=None, when=when,
                action={'type': 'candidate', 'target': target or name})
    return item


def profile(edges=()):
    return {'profile_id': 'synthetic', 'system': 'DIP', 'version': '3.0',
            'dictionary_match': 'exact', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
            'default_rule_policy': 'explicit_last', 'entry_policy': 'profile_defined',
            'procedure_views': ['original'], 'phases': ['early', 'basic'],
            'coverage_edges': list(edges), 'fact_providers': [], 'evidence': ['synthetic-only'], 'status': 'draft'}


def edge(source, target):
    return {'from': source, 'to': target, 'relation': 'dominates', 'condition': None}


TRUE = {'op': 'literal', 'value': True}
FALSE = {'op': 'literal', 'value': False}
UNKNOWN = {'op': 'gte', 'field': 'age', 'value': 70}


class DIPResolutionTests(unittest.TestCase):
    def test_graph_budget_boundaries_preserve_results_or_reject_before_evaluation(self):
        rules = [rule('a', TRUE), rule('b', FALSE), rule('c', UNKNOWN)]
        policy = profile([edge('rule:a', 'rule:b'), edge('rule:b', 'rule:c')])
        expected = group_dip(rules, {}, {}, policy)
        # Three nodes, two direct edges, three reachable pairs, five visits.
        for name, limit in [('MAX_DIP_RULES', 3), ('MAX_EXPANDED_EDGES', 2),
                            ('MAX_REACHABLE_PAIRS', 3), ('MAX_GRAPH_VISITS', 5)]:
            with self.subTest(name=name):
                with patch('dip_engine.'+name, limit):
                    self.assertEqual(group_dip(rules, {}, {}, policy), expected)
                    self.assertEqual(group_dip(rules, {}, {}, policy), expected)
                with patch('dip_engine.'+name, limit-1), patch(
                        'dip_engine.evaluate_rule', side_effect=AssertionError('must not evaluate')):
                    with self.assertRaisesRegex(ValueError, 'DIP graph resource limit exceeded'):
                        group_dip(rules, {}, {}, policy)

    def test_profile_declaration_limits_accept_boundary(self):
        policy = profile([edge('early', 'basic'), edge('phase:early', 'phase:basic')])
        for name in ('MAX_DIP_PHASES', 'MAX_DIP_COVERAGE_EDGES'):
            with self.subTest(name=name):
                with patch('validate_profile.'+name, 2):
                    self.assertEqual(validate_profile(policy), [])
                with patch('validate_profile.'+name, 1):
                    self.assertIn('DIP graph resource limit exceeded', validate_profile(policy)[0])

    def test_repeated_phase_aliases_count_unique_pairs_but_consume_work(self):
        rules = [rule('a', TRUE), rule('b', TRUE), rule('c', UNKNOWN, 'basic'), rule('d', UNKNOWN, 'basic')]
        policy = profile([edge('early', 'basic'), edge('phase:early', 'phase:basic')])
        with patch('dip_engine.MAX_EXPANDED_EDGES', 4), patch('dip_engine.MAX_REACHABLE_PAIRS', 4), \
                patch('dip_engine.MAX_GRAPH_VISITS', 12):
            result = group_dip(rules, {}, {}, policy)
        self.assertEqual(result['status'], 'ambiguous')
        self.assertEqual(result['candidate_resolution']['unresolved_rule_ids'], [])
        self.assertEqual(result['candidate_resolution']['dominated_by'], {'c': ['a', 'b'], 'd': ['a', 'b']})
        with patch('dip_engine.MAX_GRAPH_VISITS', 11):
            with self.assertRaisesRegex(ValueError, 'graph visits'):
                dominance_graph(rules, policy)

    def test_dense_phase_product_hits_default_limit(self):
        # One declaration expands to 100,489 edges, above the default 100,000.
        rules = [rule(f'a{i}', FALSE) for i in range(317)]
        rules += [rule(f'b{i}', FALSE, 'basic') for i in range(317)]
        with self.assertRaisesRegex(ValueError, 'resource limit exceeded: expanded edges'):
            dominance_graph(rules, profile([edge('early', 'basic')]))

    def test_long_raw_coverage_chain_and_cycle_do_not_recurse(self):
        edges = [edge(f'rule:r{i}', f'rule:r{i+1}') for i in range(1099)]
        self.assertEqual(validate_profile(profile(edges)), [])
        cyclic = profile(edges + [edge('rule:r1099', 'rule:r0')])
        self.assertIn('coverage_edges must form a DAG', validate_profile(cyclic))

    def test_priority_does_not_invent_dominance(self):
        rules = [rule('a', TRUE), rule('b', TRUE)]
        rules[0]['priority'] = 0
        rules[1]['priority'] = 100
        self.assertEqual(group_dip(rules, {}, {}, profile())['status'], 'ambiguous')
        result = group_dip(rules, {}, {}, profile([edge('rule:b', 'rule:a')]))
        self.assertEqual(result['group'], 'b')
        self.assertEqual(result['candidate_resolution']['dominated_by'], {'a': ['b']})
        self.assertEqual([event['outcome'] for event in result['trace']], ['matched', 'matched'])

    def test_only_dominated_unknown_can_be_ignored(self):
        rules = [rule('a', TRUE), rule('b', UNKNOWN)]
        resolved = group_dip(rules, {}, {}, profile([edge('rule:a', 'rule:b')]))
        self.assertEqual(resolved['group'], 'a')
        self.assertEqual(resolved['missing_paths'], [])
        self.assertEqual(resolved['trace'][1]['outcome'], 'unknown')
        for policy in (profile(), profile([edge('rule:b', 'rule:a')])):
            result = group_dip(rules, {}, {}, policy)
            self.assertEqual(result['status'], 'insufficient_data')
            self.assertEqual(result['missing_paths'], ['/case/age'])

    def test_unknown_can_resolve_multiple_true_candidates(self):
        rules = [rule('a', TRUE), rule('b', TRUE), rule('c', UNKNOWN)]
        policy = profile([edge('rule:c', 'rule:a'), edge('rule:c', 'rule:b')])
        self.assertEqual(group_dip(rules, {}, {}, policy)['status'], 'insufficient_data')
        self.assertEqual(group_dip(rules, {'age': 80}, {}, policy)['group'], 'c')
        self.assertEqual(group_dip(rules, {'age': 20}, {}, policy)['status'], 'ambiguous')

    def test_transitive_phase_dominance_and_alias_cycles(self):
        rules = [rule('a', TRUE), rule('b', FALSE, 'basic'), rule('c', UNKNOWN, 'basic')]
        result = group_dip(rules, {}, {}, profile([edge('phase:early', 'basic')]))
        self.assertEqual(result['group'], 'a')
        result = group_dip(rules, {}, {}, profile([edge('rule:a', 'rule:b'), edge('rule:b', 'rule:c')]))
        self.assertEqual(result['group'], 'a')
        with self.assertRaisesRegex(ValueError, 'DAG'):
            dominance_graph(rules, profile([edge('early', 'rule:a')]))
        with self.assertRaisesRegex(ValueError, 'DAG'):
            dominance_graph(rules, profile([edge('phase:early', 'basic'), edge('rule:c', 'rule:a')]))

    def test_same_target_does_not_merge_distinct_source_candidates(self):
        rules = [rule('a', TRUE, target='same'), rule('b', TRUE, target='same')]
        self.assertEqual(group_dip(rules, {}, {}, profile())['status'], 'ambiguous')
        self.assertEqual(group_dip(rules, {}, {}, profile([edge('rule:a', 'rule:b')]))['group'], 'same')

    def test_unsupported_policy_and_missing_references_fail_closed(self):
        rules = [rule('a', TRUE), rule('b', TRUE, 'basic')]
        for change in ({'relation': 'excludes'}, {'relation': 'fallback'}, {'condition': 'age >= 70'},
                       {'from': 'phase:missing'}, {'from': 'rule:missing'}):
            policy = profile([dict(edge('early', 'basic'), **change)])
            with self.subTest(change=change), self.assertRaises(ValueError):
                dominance_graph(rules, policy)
        for changes in ({'procedure_views': ['original', 'conservative']}, {'unknown_policy': 'profile_defined'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                dominance_graph(rules, dict(profile(), **changes))
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            dominance_graph([rules[0], copy.deepcopy(rules[0])], profile())

    def test_no_matches_and_all_unknown(self):
        self.assertEqual(group_dip([rule('a', FALSE)], {}, {}, profile())['status'], 'ungrouped')
        self.assertEqual(group_dip([rule('a', UNKNOWN)], {}, {}, profile())['status'], 'insufficient_data')
