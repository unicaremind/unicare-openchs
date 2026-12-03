"""Catalog-bound research execution uses synthetic rules and explicit expected outcomes."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from artifact_hash import artifact_hash, canonical_json
from build_icd11_dictionary_source import APPROVAL_SCOPE
from load_package import CaseInputError, group_package, load_package
from batch_runner import run_batch
from bounded_json import JSONBudget, bounded_json_loads
from dictionary_import import compile_source


class ICD11ExecutionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.package = self.root / 'package'
        self.package.mkdir()
        self.catalog = {'code_system': 'ICD-11-MMS', 'source_sha256': 'a' * 64,
                        'records': [{'code': code, 'valid_code': valid, 'name': 'synthetic',
                                     'kind': kind, 'source_coordinates': 'S!A1:C1'}
                                    for code, valid, kind in [('A.0', True, 'code'),
                                        ('A.1', True, 'code'), ('A', False, 'code'),
                                        ('第1章', False, 'chapter'), ('L1-A', False, 'level_marker')]]}
        approval = self.root / 'approval.json'
        approval.write_text(json.dumps({'policy_confirmations': [{'scope': APPROVAL_SCOPE,
            'content_binding': {'workbook_sha256': 'a' * 64,
                               'catalog_canonical_sha256': hashlib.sha256(canonical_json(self.catalog)).hexdigest()}}]}))
        p = patch('build_icd11_dictionary_source.APPROVAL_PATH', approval)
        p.start(); self.addCleanup(p.stop)
        self.manifest = json.loads((ROOT / 'tests/fixtures/draft-package.json').read_text())
        self.manifest.update(semantic_profile='synthetic',
            code_dictionary_systems={'diagnosis': 'ICD-11-MMS-CN', 'procedure': 'synthetic'},
            code_dictionary_versions={'diagnosis': 'snapshot:' + 'a' * 64, 'procedure': 'test'})
        self.profile = {'profile_id': 'synthetic', 'system': 'DIP', 'version': '3.0',
                        'dictionary_match': 'exact', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                        'default_rule_policy': 'explicit_last', 'entry_policy': 'profile_defined',
                        'procedure_views': ['original'], 'phases': ['early'], 'coverage_edges': [],
                        'fact_providers': [], 'evidence': ['synthetic-only'], 'status': 'draft'}
        self.rule = json.loads((ROOT / 'tests/fixtures/synthetic-ir.json').read_text())
        self.rule.update(system='DIP', phase='early', parent=None, when={'op': 'literal', 'value': True})
        (self.package / 'rules.jsonl').write_text(json.dumps(self.rule) + '\n')
        (self.package / 'icd11-catalog.json').write_text(json.dumps(self.catalog))
        self.case = {'principal_diagnosis': 'A.0', 'secondary_diagnoses': ['A.1'],
                     'diagnosis_code_system': 'ICD-11-MMS-CN',
                     'diagnosis_code_system_version': 'snapshot:' + 'a' * 64,
                     'procedure_code_system': 'synthetic', 'procedure_code_system_version': 'test'}
        self.rehash()

    def rehash(self):
        (self.package / 'manifest.json').write_text(json.dumps(self.manifest))
        (self.package / 'semantic-profile.json').write_text(json.dumps(self.profile))
        self.manifest['artifact_hash'] = artifact_hash(self.package)
        (self.package / 'manifest.json').write_text(json.dumps(self.manifest))

    def test_dip_checks_principal_and_secondary_before_rules(self):
        self.assertEqual(group_package(self.package, self.case, mode='research')['status'], 'grouped')
        for code in ('A', '第1章', 'L1-A', 'A.0&X', 'UNKNOWN'):
            for field, value in (('principal_diagnosis', code), ('secondary_diagnoses', ['A.1', code])):
                with self.subTest(code=code, field=field), patch('load_package.group_dip', side_effect=AssertionError('must not execute')):
                    with self.assertRaises(CaseInputError) as error:
                        group_package(self.package, dict(self.case, **{field: value}), mode='research')
                    self.assertNotIn(code, str(error.exception))
        result = group_package(self.package, dict(self.case, secondary_diagnoses=None, diagnoses_complete=False), mode='research')
        self.assertEqual(result['status'], 'grouped')  # Literal-true rule needs no secondary evidence.

    def add_hierarchy(self):
        source = {'format_version': '1.0', 'dictionaries': {'diagnosis': {
            'code_system': 'ICD-11-MMS-CN', 'version': 'snapshot:' + 'a' * 64,
            'provenance': {'publisher': 'synthetic', 'release': 'test',
                           'license': 'synthetic', 'upstream_sha256': 'a' * 64},
            'nodes': [{'code': code, 'parents': parents, 'source_coordinates': ['S!A1:C1']}
                      for code, parents in [('A', []), ('A.0', ['A']), ('A.1', [])]]}}}
        data = canonical_json(source) + b'\n'
        dictionaries, report = compile_source(data)
        for name, content in [('dictionary-source.json', data),
                              ('dictionaries.json', canonical_json(dictionaries) + b'\n'),
                              ('dictionary-import-report.json', canonical_json(report) + b'\n')]:
            (self.package / name).write_bytes(content)
        self.rule['when'] = {'op': 'code_descendant_of', 'field': 'principal_diagnosis',
                             'dictionary': 'diagnosis', 'code': 'A'}
        (self.package / 'rules.jsonl').write_text(json.dumps(self.rule) + '\n')
        self.rehash()

    def test_catalog_and_imported_hierarchy_execute_together(self):
        self.add_hierarchy()
        self.assertEqual(group_package(self.package, self.case, mode='research')['status'], 'grouped')
        self.assertEqual(group_package(self.package, dict(self.case, principal_diagnosis='A.1'),
                                       mode='research')['status'], 'ungrouped')
        with self.assertRaises(CaseInputError):
            group_package(self.package, dict(self.case, principal_diagnosis='A'), mode='research')

    def test_catalog_budget_boundary_and_remaining_shared_budget(self):
        self.add_hierarchy()
        counts = {}
        for path in self.package.iterdir():
            budget = JSONBudget()
            bounded_json_loads(path.read_bytes(), source=path.name, budget=budget)
            counts[path.name] = budget.tokens
        catalog_tokens = counts.pop('icd11-catalog.json')
        with patch('load_package.MAX_ICD11_CATALOG_TOKENS', catalog_tokens):
            load_package(self.package)
        with patch('load_package.MAX_ICD11_CATALOG_TOKENS', catalog_tokens - 1):
            with self.assertRaisesRegex(ValueError, 'tokens: icd11-catalog.json'):
                load_package(self.package)
        # Every file fits individually; their shared total must still be enforced.
        shared_limit = sum(counts.values()) - 1
        self.assertGreater(shared_limit, max(catalog_tokens, *counts.values()))
        with patch('bounded_json.MAX_JSON_TOKENS', shared_limit):
            with self.assertRaisesRegex(ValueError, 'tokens: dictionary-import-report.json'):
                load_package(self.package)

    def test_missing_tampered_and_wrong_identity_catalogs_fail_at_load(self):
        path = self.package / 'icd11-catalog.json'
        original = path.read_bytes()
        path.unlink(); self.rehash()
        with self.assertRaisesRegex(ValueError, 'requires icd11-catalog'):
            load_package(self.package)
        changed = json.loads(original)
        changed['records'][2]['valid_code'] = True
        path.write_text(json.dumps(changed)); self.rehash()
        with self.assertRaisesRegex(ValueError, 'binding mismatch'):
            load_package(self.package)
        path.write_bytes(original)
        for field in ('code_dictionary_systems', 'code_dictionary_versions'):
            old = self.manifest[field]['diagnosis']
            self.manifest[field]['diagnosis'] = 'wrong'; self.rehash()
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'system or version mismatch'):
                load_package(self.package)
            self.manifest[field]['diagnosis'] = old

    def test_drg_uses_the_same_case_boundary(self):
        self.manifest['system'] = 'DRG'
        self.profile.update(system='DRG', phases=['mdc', 'adrg', 'drg'], entry_policy='ordered_first_match', fact_providers=['drg.cc_mcc'])
        rules = [dict(self.rule, id=name, system='DRG', phase=phase, parent=parent,
                      action={'type': 'candidate', 'target': name})
                 for name, phase, parent in [('M', 'mdc', None), ('A', 'adrg', 'M'), ('G', 'drg', 'A')]]
        (self.package / 'rules.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rules))
        (self.package / 'drg-execution-plan.json').write_text(json.dumps(
            {'selection': 'ordered_first_match', 'no_adrg_match': 'stop', 'default_drg_rule_ids': ['G']}))
        self.rehash()
        self.assertEqual(group_package(self.package, self.case, mode='research', registered_fact_providers=['drg.cc_mcc'])['group'], 'G')
        with self.assertRaises(CaseInputError):
            group_package(self.package, dict(self.case, secondary_diagnoses=['A']), mode='research', registered_fact_providers=['drg.cc_mcc'])

    def test_batch_isolation_and_snapshot(self):
        cases = self.root / 'cases.jsonl'
        cases.write_text(''.join(json.dumps(c) + '\n' for c in
                         [dict(self.case, principal_diagnosis='PRIVATE_INVALID'), self.case, self.case]))
        stream = run_batch(self.package, cases, mode='research')
        first = next(stream)
        self.assertEqual(first['error_code'], 'CASE_INVALID')
        (self.package / 'icd11-catalog.json').write_text('{}')
        rest = list(stream)
        self.assertEqual(rest[-1]['succeeded'], 2)
        self.assertEqual(rest[-1]['failed'], 1)
        self.assertNotIn('PRIVATE_INVALID', json.dumps([first, *rest]))

    def test_forged_release_flags_cannot_enable_production(self):
        self.manifest.update(status='verified', production_ready=True, effective_from='2026-09-01',
                             effective_until='2026-09-30', review_evidence=['synthetic'],
                             code_license='synthetic', rules_license='synthetic')
        self.manifest['gates'] = {key: True for key in self.manifest['gates']}
        self.profile['status'] = 'verified'; self.rehash()
        with self.assertRaisesRegex(ValueError, 'research ICD-11 catalog'):
            group_package(self.package, self.case)
