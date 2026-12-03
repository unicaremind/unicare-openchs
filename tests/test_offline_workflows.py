"""Public CLI and loader coverage using explicit, hand-authored synthetic expectations."""
from copy import deepcopy
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from batch_io import read_records
from batch_runner import run_batch
from load_package import group_package, load_package
from package_compare import compare_packages, result_projection, _dictionary_diff
from validate_cases import validate_cases

CASE = {'principal_diagnosis': 'A09.0', 'principal_procedure': 'P',
        'diagnosis_code_system': 'synthetic', 'diagnosis_code_system_version': 'test',
        'procedure_code_system': 'synthetic', 'procedure_code_system_version': 'test'}


class OfflineWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.package = self.root/'package'
        self.package.mkdir()
        self.manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
        self.manifest.update(semantic_profile='synthetic', code_dictionary_versions={'diagnosis': 'test', 'procedure': 'test'},
                             code_dictionary_systems={'diagnosis': 'synthetic', 'procedure': 'synthetic'})
        self.profile = {'profile_id': 'synthetic', 'system': 'DIP', 'version': '3.0',
                        'dictionary_match': 'exact', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                        'default_rule_policy': 'explicit_last', 'entry_policy': 'profile_defined',
                        'procedure_views': ['original'], 'phases': ['early'], 'coverage_edges': [],
                        'fact_providers': [], 'evidence': ['synthetic-only'], 'status': 'draft'}
        self.rule = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        self.rule.update(system='DIP', phase='early', parent=None)
        self.rules = [self.rule]
        self.sets = {'synthetic-operations': ['P']}
        self.write_package()
        self.cases = self.root/'cases.jsonl'
        self.write_cases([CASE])

    def write_package(self):
        for name, value in [('manifest.json', self.manifest), ('semantic-profile.json', self.profile), ('sets.json', self.sets)]:
            (self.package/name).write_text(json.dumps(value))
        (self.package/'rules.jsonl').write_text(''.join(json.dumps(rule)+'\n' for rule in self.rules))
        self.manifest['artifact_hash'] = artifact_hash(self.package)
        (self.package/'manifest.json').write_text(json.dumps(self.manifest))

    def write_cases(self, cases):
        self.cases.write_text(''.join(json.dumps(case)+'\n' for case in cases))

    def run_cli(self, *args, seed='1'):
        return subprocess.run([sys.executable, str(ROOT/'scripts/research_cli.py'), *map(str, args)],
                              capture_output=True, text=True, env=dict(os.environ, PYTHONHASHSEED=seed), timeout=30)

    def evidence(self, category='synthetic'):
        # Never call the engine to construct expected answers.
        return {'review_status': category, 'case': deepcopy(CASE),
                'artifact_hash': self.manifest['artifact_hash'],
                'code_dictionary_versions': dict(self.manifest['code_dictionary_versions']),
                'code_dictionary_systems': dict(self.manifest['code_dictionary_systems']),
                'provenance': 'synthetic' if category == 'synthetic' else 'expert_review',
                'deidentified': True, 'allowed_use': 'unit-test-only',
                'reviewer': 'synthetic-test-reviewer', 'evidence': ['synthetic-test-evidence'],
                'expected': {'system': 'DIP', 'status': 'grouped', 'group': 'synthetic-group',
                             'candidates': ['synthetic-group'], 'reason_codes': [], 'missing_paths': []}}

    def test_dictionary_version_mismatch_is_isolated_in_batch(self):
        self.write_cases([dict(CASE, diagnosis_code_system_version='other'),
                          dict(CASE, procedure_code_system_version='other'), CASE])
        results = list(run_batch(self.package, self.cases, mode='research'))
        self.assertEqual(results[0], {'type': 'case', 'line': 1, 'error_code': 'CASE_INVALID'})
        self.assertEqual(results[1], {'type': 'case', 'line': 2, 'error_code': 'CASE_INVALID'})
        self.assertEqual(results[2]['result']['status'], 'grouped')
        self.assertTrue(results[3]['complete'])
        self.assertEqual(results[3]['succeeded'], 1)
        self.assertEqual(results[3]['failed'], 2)

    def test_code_system_mismatch_is_isolated_through_batch_cli(self):
        self.write_cases([dict(CASE, diagnosis_code_system='other'),
                          dict(CASE, procedure_code_system='other'), CASE])
        process = self.run_cli('batch', self.package, self.cases, '--mode', 'research')
        results = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(results[0], {'type': 'case', 'line': 1, 'error_code': 'CASE_INVALID'})
        self.assertEqual(results[1], {'type': 'case', 'line': 2, 'error_code': 'CASE_INVALID'})
        self.assertEqual(results[2]['result']['status'], 'grouped')
        self.assertTrue(results[3]['complete'])
        self.assertEqual((results[3]['succeeded'], results[3]['failed']), (1, 2))

    def test_trace_limits_preserve_decision_and_prioritize_unknown(self):
        self.rules = [dict(deepcopy(self.rule), id='negative', priority=0,
                           when={'op': 'literal', 'value': False}), self.rule,
                      dict(deepcopy(self.rule), id='unknown', priority=2,
                           when={'op': 'gte', 'field': 'age', 'value': 70})]
        self.write_package()
        full = group_package(self.package, CASE, mode='research')
        validator = Draft202012Validator(json.loads((ROOT/'schemas/group-result.schema.json').read_text()))
        for limit in (0, 1, 2, 3):
            with self.subTest(limit=limit):
                result = group_package(self.package, CASE, mode='research', trace_limit=limit)
                validator.validate(result)
                self.assertEqual(result_projection(result), result_projection(full))
                self.assertEqual(len(result['trace']), limit)
                self.assertEqual(result['trace_truncated'], limit < 3)
                if limit < 3:
                    self.assertEqual(result['details']['trace_summary']['omitted'], 3-limit)
                    self.assertEqual(result['details']['trace_summary']['decision_events_complete'], limit >= 2)
        result = group_package(self.package, CASE, mode='research', trace_limit=2)
        self.assertEqual([e['sequence'] for e in result['trace']], [1, 2])
        self.assertEqual([e['outcome'] for e in result['trace']], ['matched', 'unknown'])
        for invalid in (-1, True, 1.5, 1001):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'trace_limit'):
                group_package(self.package, CASE, mode='research', trace_limit=invalid)

    def test_batch_isolates_invalid_rows_and_counts_all_conclusions(self):
        self.cases.write_text(json.dumps(CASE)+'\n\n{"private":"SECRET", "private":2}\n{}\n'+json.dumps(dict(CASE, principal_procedure='X'))+'\n')
        results = list(run_batch(self.package, self.cases, mode='research'))
        self.assertEqual([r['line'] for r in results[:-1]], [1, 3, 4, 5])
        summary = results[-1]
        self.assertEqual((summary['total'], summary['succeeded'], summary['failed']), (4, 2, 2))
        self.assertEqual(summary['statuses'], {'grouped': 1, 'ungrouped': 1})
        self.assertEqual(summary['reason_codes'], {'NO_MATCH': 1})
        self.assertNotIn('SECRET', json.dumps(results))

    def test_batch_uses_one_snapshot_even_if_disk_changes_mid_run(self):
        self.write_cases([CASE, CASE])
        with patch('batch_runner.load_package', wraps=load_package) as loader:
            run = run_batch(self.package, self.cases, mode='research')
            first = next(run)
            (self.package/'sets.json').write_text('{"synthetic-operations":["X"]}')
            second, summary = list(run)
            self.assertEqual(first['result'], second['result'])
            self.assertEqual(loader.call_count, 1)
            self.assertTrue(summary['complete'])
        with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
            list(run_batch(self.package, self.cases, mode='research'))

    def test_package_or_engine_failure_never_becomes_a_case_error(self):
        with patch('batch_runner.read_records', side_effect=AssertionError('must not read cases')):
            with self.assertRaisesRegex(ValueError, 'production execution requires'):
                list(run_batch(self.package, self.cases))
        with patch('load_package.group_dip', side_effect=RuntimeError('private data')):
            with self.assertRaises(RuntimeError):
                list(run_batch(self.package, self.cases, mode='research'))

    def test_batch_empty_input_still_checks_package_and_has_a_summary(self):
        self.write_cases([])
        result = list(run_batch(self.package, self.cases, mode='research'))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['total'], 0)
        with self.assertRaises(ValueError):
            list(run_batch(self.package, self.cases))

    def test_reports_bind_exact_input_bytes_and_execution_source(self):
        report = list(run_batch(self.package, self.cases, mode='research'))[-1]
        self.assertEqual(report['cases_sha256'], hashlib.sha256(self.cases.read_bytes()).hexdigest())
        self.assertEqual(len(report['execution_identity']['source_sha256']), 64)
        self.cases.write_bytes(self.cases.read_bytes()+b'\n')
        changed = list(run_batch(self.package, self.cases, mode='research'))[-1]
        self.assertNotEqual(report['cases_sha256'], changed['cases_sha256'])
        self.assertEqual(report['execution_identity'], changed['execution_identity'])

    def test_drg_batch_uses_hierarchy_and_missing_plan_aborts_even_empty_batch(self):
        self.manifest['system'] = 'DRG'
        self.profile.update(system='DRG', phases=['mdc', 'adrg', 'drg'], entry_policy='ordered_first_match',
                            fact_providers=['drg.cc_mcc'])
        self.rules = []
        for identifier, phase, parent in [('M', 'mdc', None), ('A', 'adrg', 'M'), ('G', 'drg', 'A')]:
            self.rules.append(dict(deepcopy(self.rule), id=identifier, system='DRG', phase=phase, parent=parent,
                                   when={'op': 'literal', 'value': True}, action={'type': 'candidate', 'target': identifier}))
        self.write_package()
        self.write_cases([])
        with self.assertRaisesRegex(ValueError, 'drg-execution-plan'):
            list(run_batch(self.package, self.cases, mode='research', registered_fact_providers=['drg.cc_mcc']))
        (self.package/'drg-execution-plan.json').write_text(json.dumps(
            {'selection': 'ordered_first_match', 'no_adrg_match': 'stop', 'default_drg_rule_ids': ['G']}))
        self.write_package()
        self.write_cases([CASE, CASE])
        results = list(run_batch(self.package, self.cases, mode='research', trace_limit=1,
                                 registered_fact_providers=['drg.cc_mcc']))
        self.assertEqual(results[0]['result']['group'], 'G')
        self.assertEqual(results[0]['result']['details']['mdc'], 'M')
        self.assertEqual(results[0]['result'], results[1]['result'])
        self.assertFalse(results[0]['result']['details']['trace_summary']['decision_events_complete'])

    def test_batch_resource_abort_never_emits_completion_summary(self):
        self.write_cases([CASE, CASE])
        with patch('batch_io.MAX_BATCH_ROWS', 1):
            run = run_batch(self.package, self.cases, mode='research')
            self.assertEqual(next(run)['type'], 'case')
            with self.assertRaisesRegex(ValueError, 'rows'):
                next(run)

    def test_batch_line_total_and_row_limits_are_inclusive(self):
        self.cases.write_bytes(b'{}\n{}\n')
        for name, limit in [('MAX_LINE_BYTES', 3), ('MAX_BATCH_BYTES', 6), ('MAX_BATCH_ROWS', 2)]:
            with self.subTest(name=name):
                with patch('batch_io.'+name, limit):
                    self.assertEqual(len(list(read_records(self.cases))), 2)
                with patch('batch_io.'+name, limit-1):
                    with self.assertRaisesRegex(ValueError, 'batch resource limit'):
                        list(read_records(self.cases))

    def test_batch_rejects_non_regular_files_and_invalid_json_without_echo(self):
        link = self.root/'link'; link.symlink_to(self.cases)
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            list(read_records(link))
        if hasattr(os, 'mkfifo'):
            fifo = self.root/'fifo'; os.mkfifo(fifo)
            with self.assertRaisesRegex(ValueError, 'regular file'):
                list(read_records(fifo))
        self.cases.write_bytes(b'\xff\n{"secret":NaN}\n')
        self.assertEqual(list(read_records(self.cases)), [(1, None, 'INPUT_JSON_INVALID'), (2, None, 'INPUT_JSON_INVALID')])

    def test_compare_detects_set_change_and_replays_cases(self):
        before = self.package
        self.package = self.root/'after'; self.package.mkdir()
        self.sets = {'synthetic-operations': ['X']}
        self.write_package()
        self.write_cases([CASE, dict(CASE, principal_procedure='Y'), {}])
        report = compare_packages(before, self.package, self.cases, mode='research')
        self.assertEqual(report['package_diff']['sets']['changed'], ['synthetic-operations'])
        self.assertIn('sets.json', report['package_diff']['files']['changed'])
        self.assertEqual({k: report['replay'][k] for k in ('total', 'changed', 'unchanged', 'invalid')},
                         {'total': 3, 'changed': 1, 'unchanged': 1, 'invalid': 1})
        self.assertFalse(report['independent_validation'])

    def test_dictionary_diff_reports_closure_member_changes(self):
        before = {'diagnosis': {'code_system': 'ICD', 'version': 'v1',
                                'closures': {'A': ['A', 'A.1'], 'B': ['B']}}}
        after = {'diagnosis': {'code_system': 'ICD', 'version': 'v2',
                               'closures': {'A': ['A', 'A.1', 'A.2'], 'C': ['C']}}}
        namespaces, details = _dictionary_diff(before, after)
        self.assertEqual(namespaces['changed'], ['diagnosis'])
        self.assertEqual(details['diagnosis']['version_changed'], True)
        self.assertEqual(details['diagnosis']['closures']['added'], ['C'])
        self.assertEqual(details['diagnosis']['closures']['removed'], ['B'])
        self.assertEqual(details['diagnosis']['member_changes']['A'],
                         {'added': ['A.2'], 'removed': []})
    def test_identical_packages_and_rule_order_changes_are_visible(self):
        same = compare_packages(self.package, self.package, self.cases, mode='research')
        self.assertEqual(same['replay']['unchanged'], 1)
        before = self.package
        self.package = self.root/'after'; self.package.mkdir()
        self.rules = [dict(deepcopy(self.rule), id='other', when={'op': 'literal', 'value': False}), self.rule]
        self.write_package()
        diff = compare_packages(before, self.package, mode='research')['package_diff']
        self.assertEqual(diff['rules']['added'], ['other'])
        self.assertTrue(diff['rule_order_changed'])

    def test_replay_does_not_hide_unknown_candidate_changes(self):
        before = self.package
        self.package = self.root/'after'; self.package.mkdir()
        self.rules.append(dict(deepcopy(self.rule), id='unknown', when={'op': 'gte', 'field': 'age', 'value': 70}))
        self.write_package()
        report = compare_packages(before, self.package, self.cases, mode='research')
        self.assertEqual(report['replay']['changed'], 1)
        self.assertIn('status', report['replay']['records'][0]['changed_fields'])
        self.assertIn('details', report['replay']['records'][0]['changed_fields'])

    def test_external_expectations_separate_pending_synthetic_and_reviewed(self):
        self.write_cases([{'review_status': 'pending'}, self.evidence(), self.evidence('reviewed')])
        report = validate_cases(self.package, self.cases, mode='research')
        self.assertEqual(report['counts']['pending'], 1)
        self.assertEqual(report['counts']['synthetic_passed'], 1)
        self.assertEqual(report['counts']['reviewed_passed'], 1)
        self.assertEqual(report['reviewed_pass_rate'], 1.0)
        self.assertFalse(report['release_authorized'])
        self.assertFalse(report['evidence_authenticity_verified'])

    def test_pending_and_synthetic_only_have_no_independent_pass_rate(self):
        self.write_cases([{'review_status': 'pending'}, self.evidence()])
        report = validate_cases(self.package, self.cases, mode='research')
        self.assertIsNone(report['reviewed_pass_rate'])
        process = self.run_cli('validate', self.package, self.cases, '--mode', 'research')
        self.assertEqual(process.returncode, 1)

    def test_evidence_binding_and_review_requirements_fail_closed(self):
        changes = [dict(artifact_hash='f'*64), dict(code_dictionary_systems={}), dict(code_dictionary_versions={}),
                   dict(reviewer=' '), dict(evidence=[]), dict(provenance='synthetic'), dict(deidentified=False)]
        for change in changes:
            with self.subTest(change=change):
                self.write_cases([dict(self.evidence('reviewed'), **change)])
                report = validate_cases(self.package, self.cases, mode='research')
                self.assertEqual(report['counts']['invalid'], 1)
                self.assertEqual(report['counts']['reviewed'], 0)

    def test_evidence_system_declaration_is_required_before_execution(self):
        for category in ('synthetic', 'reviewed'):
            for systems in (None, {}, {'diagnosis': 'synthetic'},
                            {'diagnosis': 'synthetic', 'procedure': ' '},
                            {'diagnosis': 'synthetic', 'procedure': 'synthetic', 'extra': 'other'}):
                record = self.evidence(category)
                if systems is None:
                    record.pop('code_dictionary_systems')
                else:
                    record['code_dictionary_systems'] = systems
                self.write_cases([record])
                with self.subTest(category=category, systems=systems):
                    with patch('validate_cases._group_loaded', side_effect=AssertionError('must not execute')):
                        report = validate_cases(self.package, self.cases, mode='research')
                    self.assertEqual(report['counts']['invalid'], 1)
                    self.assertEqual(report['counts'][category], 0)
                    self.assertEqual(report['records'][0]['error_code'], 'VALIDATION_RECORD_INVALID')
                    self.assertIsNone(report['reviewed_pass_rate'])

    def test_same_version_different_evidence_system_never_executes(self):
        for namespace in ('diagnosis', 'procedure'):
            record = self.evidence('reviewed')
            record['code_dictionary_systems'][namespace] = 'PRIVATE_OTHER_SYSTEM'
            self.write_cases([record])
            with self.subTest(namespace=namespace):
                with patch('validate_cases._group_loaded', side_effect=AssertionError('must not execute')):
                    report = validate_cases(self.package, self.cases, mode='research')
                self.assertEqual(report['records'][0]['error_code'], 'EVIDENCE_PACKAGE_BINDING_MISMATCH')
                self.assertEqual(report['counts']['reviewed'], 0)
                self.assertNotIn('PRIVATE_OTHER_SYSTEM', json.dumps(report))

    def test_validation_cli_separates_evidence_and_case_identity_errors(self):
        missing = self.evidence('reviewed')
        missing.pop('code_dictionary_systems')
        mismatch = self.evidence('reviewed')
        mismatch['code_dictionary_systems']['diagnosis'] = 'other'
        wrong_case = self.evidence('reviewed')
        wrong_case['case']['procedure_code_system'] = 'other'
        self.write_cases([missing, mismatch, wrong_case, self.evidence('reviewed')])
        process = self.run_cli('validate', self.package, self.cases, '--mode', 'research')
        self.assertEqual(process.returncode, 1, process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual([r['error_code'] for r in report['records'][:3]],
                         ['VALIDATION_RECORD_INVALID', 'EVIDENCE_PACKAGE_BINDING_MISMATCH', 'CASE_INVALID'])
        self.assertEqual(report['counts']['invalid'], 3)
        self.assertEqual(report['counts']['reviewed_passed'], 1)
        self.assertEqual(report['counts']['reviewed'], 1)
        self.assertFalse(report['release_authorized'])

    def test_validation_mismatch_is_reported_without_expected_or_case_values(self):
        record = self.evidence('reviewed')
        record['expected']['group'] = 'PRIVATE_EXPECTED_GROUP'
        self.write_cases([record])
        report = validate_cases(self.package, self.cases, mode='research')
        self.assertEqual(report['counts']['reviewed_failed'], 1)
        self.assertEqual(report['records'][0]['mismatched_fields'], ['group'])
        self.assertNotIn('PRIVATE_EXPECTED_GROUP', json.dumps(report))
        self.assertNotIn('principal_diagnosis', json.dumps(report))

    def test_duplicate_cases_cannot_inflate_reviewed_pass_rate(self):
        first = self.evidence('reviewed')
        second = deepcopy(first)
        second['reviewer'] = 'another-synthetic-reviewer'
        self.write_cases([first, second])
        report = validate_cases(self.package, self.cases, mode='research')
        self.assertEqual(report['counts']['reviewed'], 1)
        self.assertEqual(report['counts']['invalid'], 1)
        self.assertEqual(report['records'][1]['error_code'], 'DUPLICATE_VALIDATION_CASE')

    def test_schema_requires_trace_truncation_disclosure(self):
        result = group_package(self.package, CASE, mode='research', trace_limit=0)
        validator = Draft202012Validator(json.loads((ROOT/'schemas/group-result.schema.json').read_text()))
        validator.validate(result)
        del result['details']['trace_summary']
        self.assertFalse(validator.is_valid(result))

    def test_validation_observes_explicit_unknown_expected_outcome(self):
        record = self.evidence()
        record['case'].pop('principal_procedure')
        record['expected'].update(status='insufficient_data', group=None, candidates=[],
                                  reason_codes=['RULE_UNKNOWN'], missing_paths=['/case/principal_procedure'])
        self.write_cases([record])
        report = validate_cases(self.package, self.cases, mode='research')
        self.assertEqual(report['counts']['synthetic_passed'], 1)

    def test_cli_exit_status_privacy_and_cross_process_determinism(self):
        first = self.run_cli('batch', self.package, self.cases, '--mode', 'research', seed='1')
        second = self.run_cli('batch', self.package, self.cases, '--mode', 'research', seed='17')
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.write_cases([dict(CASE, secret='SENSITIVE_INPUT')])
        rejected = self.run_cli('batch', self.package, self.cases, '--mode', 'research')
        self.assertEqual(rejected.returncode, 1)
        self.assertNotIn('SENSITIVE_INPUT', rejected.stdout + rejected.stderr)
        blocked = self.run_cli('batch', self.package, self.cases)
        self.assertEqual(blocked.returncode, 2)
        self.assertEqual(blocked.stdout, '')

    def test_cli_compare_and_validation_complete_real_entrypoints(self):
        result = self.run_cli('compare', self.package, self.package, '--cases', self.cases, '--mode', 'research')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['replay']['unchanged'], 1)
        self.write_cases([self.evidence('reviewed')])
        result = self.run_cli('validate', self.package, self.cases, '--mode', 'research')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads(result.stdout)['release_authorized'])


if __name__ == '__main__':
    unittest.main()
