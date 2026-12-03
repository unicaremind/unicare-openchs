"""Coverage is witnessed execution, not local predicate truth or a gold oracle."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash, file_digest
from load_package import group_package

spec = importlib.util.spec_from_file_location('path_coverage', ROOT/'tools/opendrg-analysis/path-coverage.py')
coverage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coverage)


class DRGPathCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = self.root/'package'; self.package.mkdir()
        manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
        manifest.update(system='DRG', semantic_profile='research.test',
                        code_dictionary_systems={'diagnosis': 'research-input', 'procedure': 'research-input'})
        profile = {'profile_id': 'research.test', 'system': 'DRG', 'version': '3.0',
                   'dictionary_match': 'exact', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                   'default_rule_policy': 'explicit_last', 'entry_policy': 'ordered_first_match',
                   'procedure_views': ['original'], 'phases': ['mdc', 'adrg', 'drg'], 'coverage_edges': [],
                   'fact_providers': ['drg.cc_mcc'], 'evidence': ['synthetic-only'], 'status': 'draft'}
        base = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        rules = []
        for identifier, phase, parent, priority, expr in [
                ('M', 'mdc', None, 1, {'op': 'literal', 'value': True}),
                ('A', 'adrg', 'M', 1, {'op': 'literal', 'value': True}),
                ('B', 'adrg', 'M', 2, {'op': 'literal', 'value': True}),
                ('never', 'drg', 'A', 1, {'op': 'literal', 'value': False}),
                ('older', 'drg', 'A', 2, {'op': 'gte', 'field': 'age', 'value': 70}),
                ('default', 'drg', 'A', 3, {'op': 'literal', 'value': True}),
                ('intercepted', 'drg', 'B', 1, {'op': 'literal', 'value': True})]:
            rules.append(dict(base, id=identifier, phase=phase, parent=parent, priority=priority, when=expr,
                              action={'type': 'candidate', 'target': identifier}))
        plan = {'selection': 'ordered_first_match', 'no_adrg_match': 'stop',
                'default_drg_rule_ids': ['default', 'intercepted'],
                'terminal_outcomes': {'older': {'status': 'ambiguous', 'reason_code': 'TEST_TERMINAL'}}}
        for name, value in [('manifest.json', manifest), ('semantic-profile.json', profile),
                            ('demographic-mapping.json', {'source_sha256': '0'*64, 'status': 'draft', 'bindings': {
                                'NL': {'field': 'age', 'unit': 'completed_years', 'reference_point': 'discharge'}}}),
                            ('sets.json', {}), ('drg-execution-plan.json', plan)]:
            (self.package/name).write_text(json.dumps(value))
        (self.package/'rules.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rules))
        manifest['artifact_hash'] = artifact_hash(self.package)
        (self.package/'manifest.json').write_text(json.dumps(manifest))

    def test_actual_path_distinguishes_reached_preempted_and_no_witness(self):
        output = self.root/'coverage'
        result = coverage.audit(self.package, output, max_attempts=100)
        nodes = {r['rule_id']: r for r in json.loads((output/'node-coverage.json').read_text())}
        self.assertEqual(result['coverage']['adrg']['counts'], {'preempted': 1, 'reached': 1})
        self.assertEqual(result['coverage']['drg']['counts'], {'no_witness_found': 1, 'preempted': 1, 'reached': 2})
        self.assertEqual(nodes['B']['observations'][0]['blocking_rule_id'], 'A')
        self.assertEqual(nodes['intercepted']['observations'][0]['blocking_rule_id'], 'A')
        self.assertEqual(nodes['older']['classification'], 'reached')
        # Non-grouped terminal is still reached; a matching local B predicate is not.
        self.assertGreater(result['status_counts']['ambiguous'], 0)
        self.assertFalse(result['production_ready'])
        self.assertFalse(result['independent_gold_standard'])
        for filename, expected in result['output_sha256'].items():
            self.assertEqual(file_digest(output/filename), expected)
        cases = {r['id']: r['case'] for r in map(json.loads, (output/'cases.jsonl').read_text().splitlines())}
        # Replay each claimed witness through the public package API.
        for node in nodes.values():
            if node['classification'] == 'reached':
                grouped = group_package(self.package, cases[node['witness_id']],
                                        registered_fact_providers=['drg.cc_mcc'], mode='research')
                self.assertIn(node['rule_id'], [e['rule_id'] for e in grouped['trace'] if e['matched'] is True])

    def test_repeated_audit_is_deterministic_and_does_not_overwrite_outputs(self):
        first = coverage.audit(self.package, self.root/'one', max_attempts=100)
        second = coverage.audit(self.package, self.root/'two', max_attempts=100)
        self.assertEqual(first, second)
        with self.assertRaisesRegex(ValueError, 'empty coverage'):
            coverage.audit(self.package, self.root/'one')

    def test_source_code_repair_escapes_an_earlier_sibling(self):
        rules_path = self.package/'rules.jsonl'
        rules = [json.loads(line) for line in rules_path.read_text().splitlines()]
        rules[0]['when'] = {'op': 'in_set', 'field': 'principal_diagnosis', 'set': 'entry'}
        rules[1]['when'] = {'op': 'in_set', 'field': 'principal_diagnosis', 'set': 'first'}
        (self.package/'sets.json').write_text(json.dumps({'entry': ['J18.900', 'J19.900'], 'first': ['J18.900']}))
        rules_path.write_text(''.join(json.dumps(rule)+'\n' for rule in rules))
        manifest_path = self.package/'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['artifact_hash'] = artifact_hash(self.package)
        manifest_path.write_text(json.dumps(manifest))
        output = self.root/'repaired'
        coverage.audit(self.package, output, max_attempts=100)
        nodes = {r['rule_id']: r for r in json.loads((output/'node-coverage.json').read_text())}
        self.assertEqual(nodes['B']['after_seed_classification'], 'preempted')
        self.assertEqual(nodes['B']['classification'], 'reached')
        self.assertGreater(nodes['B']['repair_attempts'], 1)
        self.assertEqual(nodes['intercepted']['classification'], 'reached')

    def test_engine_failure_aborts_without_a_completed_summary(self):
        output = self.root/'failed'
        with patch.object(coverage, '_group_loaded', side_effect=RuntimeError('failure')):
            with self.assertRaises(RuntimeError):
                coverage.audit(self.package, output)
        self.assertFalse((output/'summary.json').exists())

    def test_budget_is_bounded_and_no_witness_never_means_unreachable(self):
        result = coverage.audit(self.package, self.root/'bounded', max_attempts=1)
        nodes = json.loads((self.root/'bounded/node-coverage.json').read_text())
        self.assertTrue(all(node['attempts'] <= 1 for node in nodes))
        self.assertIn('no witness is not proof of unreachability', result['limits'])
        for value in (0, True, 3001):
            with self.assertRaisesRegex(ValueError, 'budget'):
                coverage.audit(self.package, self.root/'invalid', max_attempts=value)


if __name__ == '__main__':
    unittest.main()
