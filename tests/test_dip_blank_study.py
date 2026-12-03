"""Blank-condition experiments use explicit hypotheses, never official expectations."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from dip_audit_io import read_audit_rows
from dip_table_compiler import is_table_row, lower_table, TableLoweringError
from load_package import group_package
from profile_dip_blank_study import study_rows, MERGE


class BlankStudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, _ = read_audit_rows(ROOT/'docs/rule-analysis/audit/rows.jsonl', is_table_row)
        cls.policy = json.loads((ROOT/'docs/rule-analysis/dip-related-blank-policy.draft.json').read_text())
        cls.by_id = {(r['source']['sheet'], r['source']['row']): r for r in cls.rows}

    def test_source_study_retains_uncompiled_specific_rows(self):
        report = study_rows(self.rows, self.policy)
        self.assertEqual(report['counts'], {'lowered_candidate': 3010,
                                           'S_DIP_BLANK_PROCEDURE': 1960, 'E_MIXED_PRECEDENCE': 23})
        self.assertEqual(report['merge_blank_rows'], 1275)
        self.assertEqual(len(report['overlap_reviews']), 143)
        item = next(r for r in report['overlap_reviews'] if r['blank']['raw']['B'] == '52')
        self.assertEqual(item['review_state'], 'blocked_by_uncompiled_sibling')
        self.assertIn(self.by_id[(MERGE, 34)]['id'], item['uncompiled_sibling_ids'])
        self.assertFalse(item['approved'])
        self.assertNotIn('coverage_edges', report)
        self.assertEqual(report, study_rows(list(reversed(self.rows)), self.policy))

    def test_default_policy_and_basic_blanks_remain_blocked(self):
        default = json.loads((ROOT/'docs/rule-analysis/dip-table-policy.draft.json').read_text())
        with self.assertRaises(TableLoweringError):
            lower_table(self.by_id[(MERGE, 266)], default)
        with self.assertRaises(TableLoweringError):
            lower_table(self.by_id[('四、基础规则下的核心病种', 22)], self.policy)
        with self.assertRaisesRegex(ValueError, 'study requires'):
            study_rows(self.rows, dict(self.policy, principal_blank='unrestricted'))

    def test_source_identity_duplicates_and_pair_budget(self):
        pair = [self.by_id[(MERGE, n)] for n in (265, 266)]
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            study_rows(pair + [pair[0]], self.policy)
        edited = copy.deepcopy(pair)
        edited[0]['source']['sha256'] = '0'*64
        with self.assertRaisesRegex(ValueError, 'source hash'):
            study_rows(edited, self.policy)
        with patch('profile_dip_blank_study.MAX_REVIEW_PAIRS', 0):
            with self.assertRaisesRegex(ValueError, 'pair limit'):
                study_rows(pair, self.policy)

    def make_package(self, path, edges=True):
        candidates = [lower_table(self.by_id[(MERGE, n)], self.policy) for n in (265, 266)]
        specific, broad = [c['ir']['id'] for c in candidates]
        profile = {'profile_id': 'blank-study-synthetic', 'system': 'DIP', 'version': '3.0',
                   'dictionary_match': 'profile_defined', 'count_mode': 'unique_codes',
                   'unknown_policy': 'block', 'default_rule_policy': 'explicit_last',
                   'entry_policy': 'profile_defined', 'procedure_views': ['original'],
                   'phases': ['merge'], 'fact_providers': [], 'status': 'draft',
                   'evidence': ['Synthetic hypothesis only; not business approval.'],
                   'coverage_edges': [{'from': 'rule:'+specific, 'to': 'rule:'+broad,
                                       'relation': 'dominates', 'condition': None}] if edges else []}
        dictionaries = {'diagnosis': {'code_system': 'synthetic-diagnosis', 'version': 'blank-study',
                                      'closures': {'C91.0': ['C91.0']}}}
        sets = {k: v for c in candidates for k, v in c['sets'].items()}
        for name, value in [('semantic-profile.json', profile), ('dictionaries.json', dictionaries),
                            ('sets.json', sets), ('dip-table-policy.json', self.policy)]:
            (path/name).write_text(json.dumps(value))
        (path/'rules.jsonl').write_text(''.join(json.dumps(c['ir'])+'\n' for c in candidates))
        manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
        manifest.update(semantic_profile=profile['profile_id'], source_sha256=[self.policy['source_sha256']],
                        code_dictionary_versions={'diagnosis': 'blank-study', 'procedure': 'blank-study'},
                        code_dictionary_systems={'diagnosis': 'synthetic-diagnosis', 'procedure': 'synthetic-procedure'})
        (path/'manifest.json').write_text(json.dumps(manifest))
        manifest['artifact_hash'] = artifact_hash(path)
        (path/'manifest.json').write_text(json.dumps(manifest))
        return [c['ir']['action']['target'] for c in candidates]

    def test_real_pair_through_package_boundary_with_explicit_hypothesis(self):
        base = {'principal_diagnosis': 'C91.0', 'principal_procedure': '41.3100',
                'diagnosis_code_system': 'synthetic-diagnosis', 'diagnosis_code_system_version': 'blank-study',
                'procedure_code_system': 'synthetic-procedure', 'procedure_code_system_version': 'blank-study'}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            specific, broad = self.make_package(path)
            # Expectations below are manually specified consequences of the test hypothesis.
            for secondary, complete, status, target in [
                (['03.3101'], True, 'grouped', specific),
                (['03.3101'], False, 'grouped', specific),
                ([], True, 'grouped', broad),
                (['unrelated'], True, 'grouped', broad),
                ([], False, 'insufficient_data', None),
                (['unrelated'], False, 'insufficient_data', None),
            ]:
                with self.subTest(secondary=secondary, complete=complete):
                    case = dict(base, secondary_procedures=secondary, procedures_complete=complete)
                    result = group_package(path, case, mode='research')
                    self.assertEqual((result['status'], result['group']), (status, target))
                    self.assertFalse(result['details']['production_ready'])
            case = dict(base, secondary_procedures=['03.3101'], procedures_complete=True)
            with self.assertRaisesRegex(ValueError, 'production execution requires'):
                group_package(path, case)
            self.assertEqual(group_package(path, dict(case, principal_procedure='unrelated'),
                                           mode='research')['status'], 'ungrouped')
            self.assertEqual(group_package(path, dict(case, principal_procedure=None, procedures_complete=False),
                                           mode='research')['status'], 'insufficient_data')
            self.make_package(path, edges=False)
            self.assertEqual(group_package(path, case, mode='research')['status'], 'ambiguous')


if __name__ == '__main__':
    unittest.main()
