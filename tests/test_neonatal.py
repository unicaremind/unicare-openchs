import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from case_adapter import adapt_case
from compile_rules import compile_report
from dip_compiler import compile_early
from load_package import load_package, group_package
from runtime import group_rules, UNKNOWN, evaluate
from code_dictionary import validate_dictionaries

# Deliberately synthetic closure; this is not a supplied official ICD dictionary.
DICTIONARIES = {'diagnosis': {'code_system': 'synthetic', 'version': 'test',
                             'closures': {'P07': ['P07', 'test-child']}}}
CASE = {'principal_diagnosis': 'unrelated', 'secondary_diagnoses': ['test-child'],
        'diagnosis_code_system': 'synthetic', 'diagnosis_code_system_version': 'test',
        'procedure_code_system': 'synthetic', 'procedure_code_system_version': 'test',
        'age_days': 28, 'birth_weight': 999}


class NeonatalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = []
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            for line in stream:
                row = json.loads(line)
                if row['source']['sheet'] == '一、先期分组' and row['source']['row'] in range(20, 24):
                    cls.rows.append(row)
        cls.rules = [compile_early(row)['ir'] for row in cls.rows]

    def test_weight_boundaries_and_day_29(self):
        for weight, row in [(0, 20), (999, 20), (1000, 21), (1499, 21),
                            (1500, 22), (1999, 22), (2000, 23), (2499, 23), (2500, None)]:
            with self.subTest(weight=weight):
                result = group_rules(self.rules, adapt_case(dict(CASE, birth_weight=weight)), {}, DICTIONARIES)
                self.assertEqual(result['group'], f'source-candidate:DIP:一、先期分组:{row}' if row else None)
                self.assertEqual(result['status'], 'grouped' if row else 'ungrouped')
        result = group_rules(self.rules, adapt_case(dict(CASE, age_days=29)), {}, DICTIONARIES)
        self.assertEqual(result['status'], 'ungrouped')

    def test_unknown_fields_and_irrelevant_unknown_short_circuit(self):
        for patch, missing in [({'age_days': None}, '/case/age_days'),
                               ({'birth_weight': None}, '/case/birth_weight'),
                               ({'secondary_diagnoses': None}, '/case/secondary_diagnoses')]:
            result = group_rules(self.rules, adapt_case(dict(CASE, **patch)), {}, DICTIONARIES)
            self.assertEqual(result['status'], 'insufficient_data')
            self.assertIn(missing, result['missing_paths'])
        result = group_rules(self.rules, adapt_case(dict(CASE, age_days=29, secondary_diagnoses=None)), {}, DICTIONARIES)
        self.assertEqual(result['status'], 'ungrouped')
        self.assertEqual(result['missing_paths'], [])

    def test_dictionary_is_explicit_not_prefix_and_positive_can_be_partial(self):
        predicate = self.rules[0]['when']['args'][0]
        self.assertIs(evaluate(predicate, adapt_case(dict(CASE, principal_diagnosis='P07', secondary_diagnoses=None)), {}, DICTIONARIES), True)
        self.assertIs(evaluate(predicate, adapt_case(dict(CASE, secondary_diagnoses=['P07.fake'])), {}, DICTIONARIES), False)
        with self.assertRaisesRegex(ValueError, 'missing dictionary closure'):
            evaluate(predicate, {}, {})

    def test_malformed_or_unrecognized_source_is_rejected(self):
        for field, value in [('F', '<=29天'), ('G', '出生体重999-0克'), ('H', '主诊断包含P07')]:
            row = copy.deepcopy(self.rows[0])
            row['raw'][field] = value
            self.assertIsNone(compile_early(row))
        invalid = copy.deepcopy(DICTIONARIES)
        invalid['diagnosis']['closures']['P07'] = ['test-child']
        with self.assertRaises(ValueError):
            validate_dictionaries(invalid)

    def test_package_dictionary_hash_and_version_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path/'rows.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in self.rows))
            report = compile_report(path)
            self.assertEqual(len(report['lowered_candidates']), 4)
            # Input audit is not part of the executable package.
            package = path/'package'
            package.mkdir()
            (package/'rules.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in self.rules))
            profile = {'profile_id': 'test-neonatal', 'system': 'DIP', 'version': '3.0',
                       'dictionary_match': 'descendant', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                       'default_rule_policy': 'explicit_last', 'entry_policy': 'profile_defined',
                       'procedure_views': ['original'], 'phases': ['early'], 'coverage_edges': [],
                       'fact_providers': [], 'evidence': ['synthetic-tests'], 'status': 'draft'}
            (package/'semantic-profile.json').write_text(json.dumps(profile))
            manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
            manifest['semantic_profile'] = profile['profile_id']
            manifest['code_dictionary_versions'] = {'diagnosis': 'test', 'procedure': 'test'}
            manifest['code_dictionary_systems'] = {'diagnosis': 'synthetic', 'procedure': 'synthetic'}
            def rehash():
                (package/'manifest.json').write_text(json.dumps(manifest))
                manifest['artifact_hash'] = artifact_hash(package)
                (package/'manifest.json').write_text(json.dumps(manifest))
            rehash()
            with self.assertRaisesRegex(ValueError, 'missing dictionary closure'):
                load_package(package)
            (package/'dictionaries.json').write_text(json.dumps(DICTIONARIES))
            rehash()
            self.assertEqual(group_package(package, CASE, {}, mode='research')['status'], 'grouped')
            for diagnoses, complete, status in [(['test-child'], False, 'grouped'),
                                                (['unrelated'], False, 'insufficient_data'),
                                                ([], False, 'insufficient_data'),
                                                ([], True, 'ungrouped')]:
                with self.subTest(diagnoses=diagnoses, complete=complete):
                    result = group_package(package, dict(CASE, secondary_diagnoses=diagnoses,
                                           diagnoses_complete=complete), mode='research')
                    self.assertEqual(result['status'], status)
                    if status == 'insufficient_data':
                        self.assertIn('/case/diagnoses_complete', result['details']['missing_paths'])
            with self.assertRaisesRegex(ValueError, 'case dictionary binding mismatch'):
                group_package(package, dict(CASE, diagnosis_code_system_version='different'), {}, mode='research')
            (package/'dictionaries.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
                load_package(package)
            (package/'dictionaries.json').write_text(json.dumps(DICTIONARIES))
            manifest['code_dictionary_versions']['diagnosis'] = 'different'
            rehash()
            with self.assertRaisesRegex(ValueError, 'manifest dictionary version mismatch'):
                load_package(package)
