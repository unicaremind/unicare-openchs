"""Package-level demographic policy checks with hand-authored synthetic rules."""
import json
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from load_package import group_package, load_package
from demographic_mapping import validate_mapping

CASE = {'principal_diagnosis': 'synthetic', 'diagnosis_code_system': 'synthetic',
        'procedure_code_system': 'synthetic', 'diagnosis_code_system_version': 'test',
        'procedure_code_system_version': 'test'}


class DemographicPackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
        self.manifest.update(system='DRG', semantic_profile='synthetic',
                             code_dictionary_systems={'diagnosis': 'synthetic', 'procedure': 'synthetic'},
                             code_dictionary_versions={'diagnosis': 'test', 'procedure': 'test'})
        self.profile = {'profile_id': 'synthetic', 'system': 'DRG', 'version': '3.0',
                        'dictionary_match': 'exact', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                        'default_rule_policy': 'explicit_last', 'entry_policy': 'ordered_first_match',
                        'procedure_views': ['original'], 'phases': ['mdc', 'adrg', 'drg'],
                        'coverage_edges': [], 'fact_providers': ['drg.cc_mcc'],
                        'evidence': ['synthetic-only'], 'status': 'draft'}
        base = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        self.rules = [dict(deepcopy(base), id=name, phase=phase, parent=parent, priority=priority,
                           when=predicate, action={'type': 'candidate', 'target': name})
                      for name, phase, parent, priority, predicate in [
                          ('M', 'mdc', None, 1, {'op': 'literal', 'value': True}),
                          ('A', 'adrg', 'M', 1, {'op': 'literal', 'value': True}),
                          ('older', 'drg', 'A', 1, {'op': 'gte', 'field': 'age', 'value': 70}),
                          ('default', 'drg', 'A', 2, {'op': 'literal', 'value': True})]]
        self.mapping = {'source_sha256': '0'*64, 'status': 'draft', 'bindings': {
            'NL': {'field': 'age', 'unit': 'completed_years', 'reference_point': 'discharge'},
            'XSRTL': {'field': 'age_days', 'unit': 'days', 'reference_point': 'discharge'},
            'XSRTZ': {'field': 'birth_weight', 'unit': 'grams', 'reference_point': 'birth'},
            'XB': {'field': 'sex', 'values': {'1': 'male', '2': 'female'}}}}
        (self.path/'drg-execution-plan.json').write_text(json.dumps({
            'selection': 'ordered_first_match', 'no_adrg_match': 'stop', 'default_drg_rule_ids': ['default']}))
        self.write()

    def write(self):
        for name, value in [('manifest.json', self.manifest), ('semantic-profile.json', self.profile),
                            ('demographic-mapping.json', self.mapping)]:
            (self.path/name).write_text(json.dumps(value))
        (self.path/'rules.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in self.rules))
        self.rehash()

    def rehash(self):
        self.manifest['artifact_hash'] = artifact_hash(self.path)
        (self.path/'manifest.json').write_text(json.dumps(self.manifest))

    def group(self, case, **options):
        return group_package(self.path, case, registered_fact_providers=['drg.cc_mcc'], **options)

    def test_missing_mapping_is_not_a_research_bypass(self):
        (self.path/'demographic-mapping.json').unlink()
        self.rehash()
        with patch('load_package.adapt_case', side_effect=AssertionError('must not read case')):
            with self.assertRaisesRegex(ValueError, 'require demographic-mapping.json'):
                self.group(CASE, mode='research')

    def test_mapping_structure_source_and_field_coverage(self):
        original = deepcopy(self.mapping)
        for kind in ('null', 'unit', 'source', 'rule_source', 'field', 'approved'):
            self.mapping = deepcopy(original)
            self.rules[2]['source']['sha256'] = '0'*64
            if kind == 'null': self.mapping = None
            if kind == 'unit': self.mapping['bindings']['NL']['unit'] = 'days'
            if kind == 'source': self.mapping['source_sha256'] = '1'*64
            if kind == 'rule_source': self.rules[2]['source']['sha256'] = '1'*64
            if kind == 'field': del self.mapping['bindings']['NL']
            if kind == 'approved': self.mapping['status'] = 'approved'
            self.write()
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                load_package(self.path, ['drg.cc_mcc'])

    def test_numeric_boundaries_and_unknown_block_terminal_default(self):
        for field, threshold, below in [('age', 70, 69), ('age_days', 29, 28), ('birth_weight', 1000, 999)]:
            self.rules[2]['when'] = {'op': 'gte', 'field': field, 'value': threshold}
            self.write()
            for value, expected in [(0, 'default'), (below, 'default'), (threshold, 'older'), (None, None)]:
                with self.subTest(field=field, value=value):
                    result = self.group(dict(CASE, **{field: value}), mode='research')
                    self.assertEqual(result['group'], expected)
                    if value is None:
                        self.assertEqual(result['status'], 'insufficient_data')
                        self.assertIn('/case/' + field, result['details']['missing_paths'])
            self.assertEqual(self.group(CASE, mode='research')['status'], 'insufficient_data')

    def test_nested_sex_unknown_never_selects_default(self):
        self.rules[2]['when'] = {'op': 'not', 'arg': {'op': 'eq', 'field': 'sex', 'value': 'male'}}
        self.write()
        for value, expected in [('male', 'default'), ('female', 'older'), ('unknown', None), (None, None)]:
            with self.subTest(value=value):
                self.assertEqual(self.group(dict(CASE, sex=value), mode='research')['group'], expected)
        del self.mapping['bindings']['XB']
        self.write()
        with self.assertRaisesRegex(ValueError, 'missing demographic field binding: sex'):
            self.group(CASE, mode='research')

    def test_policy_bytes_are_hashed_and_cannot_be_promoted(self):
        self.mapping['bindings']['NL']['reference_point'] = 'admission'
        (self.path/'demographic-mapping.json').write_text(json.dumps(self.mapping))
        with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
            self.group(CASE, mode='research')
        self.manifest.update(status='verified', production_ready=True, effective_from='2026-09-01',
                             review_evidence=['synthetic-only'], code_license='synthetic', rules_license='synthetic')
        self.manifest['gates'] = {key: True for key in self.manifest['gates']}
        self.profile['status'] = 'verified'
        self.write()
        with self.assertRaisesRegex(ValueError, 'cannot use draft demographic mappings'):
            self.group(dict(CASE, age=70))

    def test_sex_mapping_malformed_keys_raise_value_error(self):
        for key in (1, '²', '01', ''):
            self.mapping['bindings']['XB']['values'] = {key: 'male'}
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'invalid source sex code'):
                validate_mapping(self.mapping)
