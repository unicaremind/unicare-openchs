import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from cc_mcc import CCMCCProvider, compile_cc_data
from case_adapter import adapt_case
from drg_engine import group_drg
from drg_compiler import compile_drg
from load_package import group_package, load_package
from artifact_hash import artifact_hash

SOURCE = {'sha256': '0'*64, 'workbook': 'synthetic.xlsx', 'sheet': 'CC', 'cells': ['A2', 'C2', 'D2']}
DATA = {'source_sha256': '0'*64,
        'entries': {'severe': {'category': 'MCC', 'exclusion': 'EX', 'source': SOURCE},
                    'mild': {'category': 'CC', 'exclusion': None, 'source': SOURCE}},
        'exclusions': {'EX': [{'code': 'excluded-principal', 'source': dict(SOURCE, sheet='排除表')}]}}
POLICY = {'status': 'draft', 'source_sha256': '0'*64, 'exclusion_subject': 'principal_diagnosis', 'principal_duplicate': 'exclude',
          'no_exclusion': 'retain', 'matching': 'exact'}
CASE = {'principal_diagnosis': 'unrelated', 'secondary_diagnoses': [],
        'diagnosis_code_system': 'synthetic', 'diagnosis_code_system_version': 'test',
        'procedure_code_system': 'synthetic', 'procedure_code_system_version': 'test'}
PLAN = {'selection': 'ordered_first_match', 'no_adrg_match': 'stop', 'default_drg_rule_ids': ['default']}


def rules():
    template = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
    result = []
    for name, phase, parent, priority, predicate in [
        ('M', 'mdc', None, 1, {'op': 'literal', 'value': True}),
        ('A', 'adrg', 'M', 1, {'op': 'literal', 'value': True}),
        ('mcc', 'drg', 'A', 1, {'op': 'eq', 'field': 'drg.mcc', 'value': True}),
        ('cc', 'drg', 'A', 2, {'op': 'eq', 'field': 'drg.cc', 'value': True}),
        ('default', 'drg', 'A', 3, {'op': 'literal', 'value': True}),
    ]:
        result.append(dict(template, id=name, phase=phase, parent=parent, priority=priority,
                           when=predicate, action={'type': 'candidate', 'target': name}))
    return result


class CCMCCTests(unittest.TestCase):
    def test_independent_categories_exclusion_and_sources(self):
        provider = CCMCCProvider(DATA, POLICY)
        both = provider.compute(adapt_case(dict(CASE, secondary_diagnoses=['severe', 'mild'])))
        self.assertEqual(both['values'], {'drg.cc': True, 'drg.mcc': True})
        excluded = provider.compute(adapt_case(dict(CASE, principal_diagnosis='excluded-principal', secondary_diagnoses=['severe', 'mild'])))
        self.assertEqual(excluded['values'], {'drg.cc': True, 'drg.mcc': False})
        event = excluded['evidence'][0]
        self.assertEqual(event['reason'], 'exclusion_match')
        self.assertEqual(event['case_path'], '/case/secondary_diagnoses/0')
        self.assertEqual(event['exclusion_sources'][0]['sheet'], '排除表')
        self.assertEqual(excluded['evidence'][1]['reason'], 'no_exclusion')

    def test_unknown_is_not_none_severity(self):
        provider = CCMCCProvider(DATA, POLICY)
        unknown = provider.compute(adapt_case(dict(CASE, secondary_diagnoses=None)))
        self.assertEqual(unknown['values'], {'drg.cc': None, 'drg.mcc': None})
        partial = provider.compute(dict(CASE, secondary_diagnoses=['severe'], secondary_diagnoses_complete=False))
        self.assertEqual(partial['values'], {'drg.cc': None, 'drg.mcc': True})
        self.assertEqual(provider.compute(adapt_case(CASE))['values'], {'drg.cc': False, 'drg.mcc': False})

    def test_duplicate_policy_and_repeated_codes(self):
        facts = adapt_case(dict(CASE, principal_diagnosis='mild', secondary_diagnoses=['mild', 'mild']))
        excluded = CCMCCProvider(DATA, POLICY).compute(facts)
        allowed = CCMCCProvider(DATA, dict(POLICY, principal_duplicate='allow')).compute(facts)
        self.assertFalse(excluded['values']['drg.cc'])
        self.assertTrue(allowed['values']['drg.cc'])
        self.assertEqual(len(allowed['evidence']), 2)
        self.assertNotEqual(allowed['evidence'][0]['case_path'], allowed['evidence'][1]['case_path'])

    def test_returned_evidence_cannot_mutate_shared_provider(self):
        provider = CCMCCProvider(DATA, POLICY)
        facts = adapt_case(dict(CASE, secondary_diagnoses=['mild']))
        original = provider.compute(facts)
        changed = provider.compute(facts)
        changed['policy']['principal_duplicate'] = 'allow'
        changed['evidence'][0]['source']['cells'].append('X99')
        self.assertEqual(provider.compute(facts), original)

    def test_invalid_policy_source_and_exclusion_are_rejected(self):
        with self.assertRaises(ValidationError):
            CCMCCProvider(DATA, {})
        for change in ('source', 'reference', 'category'):
            data = copy.deepcopy(DATA)
            if change == 'source': data['entries']['severe']['source']['sha256'] = '1'*64
            if change == 'reference': data['entries']['severe']['exclusion'] = 'missing'
            if change == 'category': data['entries']['severe']['category'] = 'guess'
            with self.subTest(change=change), self.assertRaises(ValueError):
                CCMCCProvider(data, POLICY)

    def test_hierarchy_computes_facts_and_unknown_blocks_default(self):
        provider = CCMCCProvider(DATA, POLICY)
        for diagnoses, group in [(['severe', 'mild'], 'mcc'), (['mild'], 'cc'), ([], 'default'), (None, None)]:
            facts = adapt_case(dict(CASE, secondary_diagnoses=diagnoses))
            before = copy.deepcopy(facts)
            result = group_drg(rules(), facts, {}, PLAN, cc_mcc=provider)
            self.assertEqual(result['group'], group)
            self.assertEqual(facts, before)
            if diagnoses is None:
                self.assertEqual(result['status'], 'insufficient_data')
                self.assertEqual(result['missing_paths'], ['/case/secondary_diagnoses'])
        with self.assertRaisesRegex(ValueError, 'configured CC/MCC'):
            group_drg(rules(), adapt_case(CASE), {}, PLAN)

    def test_official_tables_preserve_counts_and_real_source_expression(self):
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            rows = [json.loads(line) for line in stream]
        data = compile_cc_data(rows)
        self.assertEqual(len(data['entries']), 7918)
        self.assertEqual(len(data['exclusions']), 148)
        self.assertEqual(sum(len(v) for v in data['exclusions'].values()), 21036)
        self.assertEqual(sum(e['exclusion'] is None for e in data['entries'].values()), 14)
        # Mechanism validation under a test policy, not approval of official policy.
        CCMCCProvider(data, dict(POLICY, source_sha256=data['source_sha256']))
        row = next(r for r in rows if r['source']['sheet'] == 'DRG' and r['raw'].get('A') == 'BB21')
        candidate = compile_drg(row, {})
        self.assertEqual(candidate['ir']['when'], {'op': 'eq', 'field': 'drg.mcc', 'value': True})
        self.assertIn('cc_mcc_policy_review', candidate['remaining_requirements'])
        self.assertFalse(candidate['production_ready'])

    def test_package_policy_is_hashed_and_required(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path/'rules.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rules()))
            (path/'drg-execution-plan.json').write_text(json.dumps(PLAN))
            profile = {'profile_id': 'test-cc', 'system': 'DRG', 'version': '3.0',
                       'dictionary_match': 'exact', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                       'default_rule_policy': 'explicit_last', 'entry_policy': 'ordered_first_match',
                       'procedure_views': ['original'], 'phases': ['mdc', 'adrg', 'drg'], 'coverage_edges': [],
                       'fact_providers': ['drg.cc_mcc'], 'evidence': ['synthetic'], 'status': 'draft'}
            (path/'semantic-profile.json').write_text(json.dumps(profile))
            manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
            manifest.update(system='DRG', semantic_profile='test-cc',
                            code_dictionary_versions={'diagnosis': 'test', 'procedure': 'test'},
                            code_dictionary_systems={'diagnosis': 'synthetic', 'procedure': 'synthetic'})
            def rehash():
                (path/'semantic-profile.json').write_text(json.dumps(profile))
                (path/'manifest.json').write_text(json.dumps(manifest))
                manifest['artifact_hash'] = artifact_hash(path)
                (path/'manifest.json').write_text(json.dumps(manifest))
            rehash()
            with self.assertRaisesRegex(ValueError, 'requires data and explicit policy'):
                load_package(path, ['drg.cc_mcc'])
            (path/'cc-mcc-data.json').write_text(json.dumps(DATA))
            (path/'cc-mcc-policy.json').write_text(json.dumps(POLICY))
            rehash()
            result = group_package(path, dict(CASE, secondary_diagnoses=['severe']), {}, ['drg.cc_mcc'], mode='research')
            self.assertEqual(result['group'], 'mcc')
            self.assertEqual(result['details']['cc_mcc']['evidence'][0]['category'], 'MCC')
            for diagnoses, complete, expected in [(['mild'], False, None), ([], False, None),
                                                   (['severe'], False, 'mcc'), ([], True, 'default'),
                                                   (['mild'], True, 'cc')]:
                with self.subTest(diagnoses=diagnoses, complete=complete):
                    result = group_package(path, dict(CASE, secondary_diagnoses=diagnoses,
                                           diagnoses_complete=complete), registered_fact_providers=['drg.cc_mcc'],
                                           mode='research')
                    self.assertEqual(result['group'], expected)
                    if expected is None:
                        self.assertEqual(result['status'], 'insufficient_data')
                        self.assertEqual(result['details']['missing_paths'], ['/case/diagnoses_complete'])
            for change, message in [({'source_sha256': '1'*64}, 'policy source differs'),
                                    ({'status': 'verified'}, 'draft')]:
                (path/'cc-mcc-policy.json').write_text(json.dumps(dict(POLICY, **change)))
                rehash()
                with self.subTest(change=change), self.assertRaisesRegex((ValueError, ValidationError), message):
                    load_package(path, ['drg.cc_mcc'])
            for field in ('status', 'source_sha256'):
                invalid = dict(POLICY)
                del invalid[field]
                (path/'cc-mcc-policy.json').write_text(json.dumps(invalid))
                rehash()
                with self.subTest(missing=field), self.assertRaises(ValidationError):
                    load_package(path, ['drg.cc_mcc'])
            (path/'cc-mcc-policy.json').write_text(json.dumps(POLICY))
            manifest.update(status='verified', production_ready=True, effective_from='2026-09-01',
                                 effective_until='2026-09-30', review_evidence=['synthetic-only'],
                                 code_license='synthetic', rules_license='synthetic')
            manifest['gates'] = {key: True for key in manifest['gates']}
            profile['status'] = 'verified'
            rehash()
            with self.assertRaisesRegex(ValueError, 'production execution cannot use draft'):
                group_package(path, dict(CASE, secondary_diagnoses=['severe']), {}, ['drg.cc_mcc'],
                              context={'region': manifest['region'], 'care_setting': manifest['care_setting'],
                                       'reference_date': '2026-09-16'})
            for namespace in ('diagnosis', 'procedure'):
                with self.subTest(namespace=namespace), self.assertRaisesRegex(
                        ValueError, 'case dictionary binding mismatch: ' + namespace):
                    group_package(path, dict(CASE, **{namespace + '_code_system_version': 'other'}),
                                  registered_fact_providers=['drg.cc_mcc'], mode='research')
            (path/'cc-mcc-policy.json').write_text(json.dumps(dict(POLICY, principal_duplicate='allow')))
            with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
                load_package(path, ['drg.cc_mcc'])
