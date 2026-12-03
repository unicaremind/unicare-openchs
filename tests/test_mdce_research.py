"""Source-bound research regression; expected workbook semantics are not clinical gold."""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
sys.path.insert(0, str(ROOT/'tools/opendrg-analysis'))
import mdce


class MDCEStudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.path = Path(cls.temp.name)
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            rows = [json.loads(line) for line in stream]
        cls.stats = mdce.build(rows, cls.path/'package')
        spec = importlib.util.spec_from_file_location('mdce_cases', ROOT/'tools/opendrg-analysis/mdce-cases.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # Boundary and terminal regressions through the complete package loader/provider/engine.
        cls.cases = module.generate(rows)
        ids = {'EK1.0.age70.mcc', 'EM1.0.age70.mcc', 'EW1.0.age70.mcc',
               'EQY.0.age45.none', 'ES4.0.age45.none'}
        selected = [c for c in cls.cases if c['id'] in ids or c['id'].startswith('missing.')]
        if not ids <= {c['id'] for c in selected}:
            raise AssertionError('source witnesses changed')
        mdce.run_cases(cls.path/'package', selected, cls.path/'results.jsonl')
        cls.results = {r['id']: r for r in map(json.loads, (cls.path/'results.jsonl').read_text().splitlines())}

    def test_complete_source_inventory_and_draft_boundary(self):
        self.assertEqual(self.stats['rules_by_phase'], {'mdc': 1, 'adrg': 29, 'drg': 68})
        self.assertEqual(self.stats['source_rows'], 100)
        self.assertEqual(len(self.stats['excluded']), 2)
        manifest = json.loads((self.path/'package/manifest.json').read_text())
        self.assertFalse(manifest['production_ready'])
        self.assertFalse(any(manifest['gates'].values()))

    def test_workbook_severity_priority_is_not_replaced_by_reference_age_order(self):
        for adrg, target in [('EK1', 'EK11'), ('EM1', 'EM11'), ('EW1', 'EW11')]:
            result = self.results[adrg+'.0.age70.mcc']['result']
            self.assertEqual((result['status'], result['group']), ('grouped', target))

    def test_qy_and_default_have_different_statuses(self):
        qy = self.results['EQY.0.age45.none']['result']
        self.assertEqual((qy['status'], qy['group'], qy['details']['terminal_target']), ('ambiguous', None, 'EQY'))
        self.assertEqual(self.results['ES4.0.age45.none']['result']['group'], 'ES45')

    def test_invalid_age_does_not_become_js_zero(self):
        self.assertIn('input_error', self.results['missing.age.'])
        for key in ('missing.age.None', 'missing.secondary_diagnoses.None', 'missing.procedures_complete.False'):
            self.assertNotEqual(self.results[key]['result']['status'], 'grouped')

    def test_research_runner_uses_dictionary_binding_and_isolates_input_errors(self):
        original = self.cases[0]
        cases = []
        for namespace in ('diagnosis', 'procedure'):
            for field in ('code_system', 'code_system_version'):
                cases.append({'id': namespace + field,
                              'case': dict(original['case'], **{namespace + '_' + field: 'other'})})
        cases.append(original)
        output = self.path/'identity-errors.jsonl'
        report = mdce.run_cases(self.path/'package', cases, output)
        self.assertEqual(report, {'cases': 5, 'input_errors': 4})
        results = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertTrue(all('case dictionary binding mismatch' in r['input_error'] for r in results[:4]))
        self.assertIn('result', results[4])
        with patch.object(mdce, '_group_loaded', side_effect=ValueError('engine failure')):
            with self.assertRaisesRegex(ValueError, 'engine failure'):
                mdce.run_cases(self.path/'package', [original], self.path/'failed.jsonl')
        self.assertFalse((self.path/'failed.jsonl').exists())


class AllMDCStudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.path = Path(cls.temp.name)
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            rows = [json.loads(line) for line in stream]
        cls.stats = mdce.build(rows, cls.path/'unique', full=True)
        mdce.build(rows, cls.path/'occurrences', full=True, count_mode='occurrences')
        base = {'age':45, 'age_days':16425, 'birth_weight':3000, 'sex':'male',
                'principal_diagnosis':'J18.900', 'secondary_diagnoses':[],
                'principal_procedure':None, 'secondary_procedures':[], 'procedures_complete':True,
                'diagnosis_code_system':'research-input', 'diagnosis_code_system_version':'unverified',
                'procedure_code_system':'research-input', 'procedure_code_system_version':'unverified'}
        variants = {
            'burn_qy': {'principal_diagnosis':'T20.000','principal_procedure':'00.0102'},
            'adult': {}, 'newborn': {'age':0,'age_days':10},
            'trauma': {'principal_diagnosis':'S25.401','secondary_diagnoses':['S24.100x011']},
            'duplicate': {'principal_diagnosis':'M16.900','principal_procedure':'81.5100','secondary_procedures':['81.5100']},
            'distinct': {'principal_diagnosis':'M16.900','principal_procedure':'81.5100','secondary_procedures':['81.5400']}}
        cases = [{'id':key,'case':dict(base, **changes)} for key, changes in variants.items()]
        cls.cases = cases
        cls.results = {}
        for mode in ('unique','occurrences'):
            mdce.run_cases(cls.path/mode, cases, cls.path/(mode+'.jsonl'))
            cls.results[mode] = {r['id']:r['result'] for r in map(json.loads,(cls.path/(mode+'.jsonl')).read_text().splitlines())}

    def test_all_source_rows_have_explicit_decisions(self):
        self.assertEqual(self.stats['source_rows'],1436)
        self.assertEqual(self.stats['compiled'],1385)
        self.assertEqual(len(self.stats['excluded']),51)
        self.assertEqual(self.stats['rules_by_phase'],{'mdc':26,'adrg':513,'drg':846})
        assumptions = json.loads((self.path/'unique/research-assumptions.json').read_text())
        self.assertEqual(len(assumptions['constant_overrides']),2)
        self.assertEqual(assumptions['routing_order'][:3],['MDCA','MDCP','MDCZ'])

    def test_loaded_executor_matches_existing_full_source_scan(self):
        from load_package import load_package, _group_loaded
        from case_adapter import adapt_case
        from drg_engine import group_drg
        from runtime import build_result
        for mode in ('unique', 'occurrences'):
            loaded = load_package(self.path/mode, ['drg.cc_mcc'])
            for case in self.cases:
                with self.subTest(mode=mode, case=case['id']):
                    decision = group_drg(loaded['rules'], adapt_case(case['case']), loaded['sets'],
                                         loaded['drg_plan'], loaded['dictionaries'], loaded['cc_mcc'])
                    scanned = build_result(decision, loaded['manifest'], loaded['manifest']['case_schema_version'])
                    scanned['details'].update(execution_mode='research', production_ready=False)
                    self.assertEqual(_group_loaded(loaded, case['case'], mode='research'),
                                     scanned)

    def test_preemption_and_failed_mdca_fallback(self):
        for key, mdc, group in [('adult','MDCE','ES45'),('newborn','MDCP','PU35'),('trauma','MDCZ','ZZ15')]:
            result = self.results['unique'][key]
            self.assertEqual((result['details']['mdc'],result['group']),(mdc,group))
            self.assertTrue(next(t for t in result['trace'] if t['rule_id']=='DRG:MDC:3')['matched'])

    def test_count_mode_is_a_real_package_policy(self):
        self.assertEqual(self.results['unique']['duplicate']['group'],'IC39')
        self.assertEqual(self.results['occurrences']['duplicate']['group'],'IC29')
        for mode in self.results:
            self.assertEqual(self.results[mode]['distinct']['group'],'IC29')
        self.assertNotEqual(self.results['unique']['duplicate']['artifact_hash'],
                            self.results['occurrences']['duplicate']['artifact_hash'])

    def test_burn_qy_remains_an_explicit_source_terminal(self):
        result = self.results['unique']['burn_qy']
        self.assertEqual(result['status'], 'ambiguous')
        self.assertIsNone(result['group'])
        self.assertEqual(result['details']['terminal_target'], 'WQY')
