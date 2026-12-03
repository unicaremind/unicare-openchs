import copy
import json
import unittest
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker, RefResolver
from validate_profile import validate as validate_profile
from validate_package_binding import validate_binding
from artifact_hash import artifact_hash
from load_package import load_package, group_package
from runtime import evaluate, evaluate_rule, group_rules, build_result, UNKNOWN
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {p.name: json.loads(p.read_text()) for p in (ROOT / 'schemas').glob('*.schema.json')}
STORE = {s['$id']: s for s in SCHEMAS.values()}


def validator(name):
    schema = SCHEMAS[name]
    return Draft202012Validator(schema, resolver=RefResolver.from_schema(schema, store=STORE), format_checker=FormatChecker())


CASE = {'principal_diagnosis': 'A09.0', 'diagnosis_code_system': 'synthetic-diagnosis',
        'diagnosis_code_system_version': 'test-1', 'procedure_code_system': 'synthetic-procedure',
        'procedure_code_system_version': 'test-1'}


class SchemaTests(unittest.TestCase):
    def test_metaschemas(self):
        for schema in SCHEMAS.values():
            Draft202012Validator.check_schema(schema)

    def test_approved_semantic_decision_requires_evidence(self):
        v=validator('semantic-decision.schema.json')
        base={'decision_id':'d1','code':'S_EMPTY_RULE','status':'pending','workbook_sha256':'0'*64,'sheet':'DRG','cells':['C20'],'interpretation':None,'evidence':[],'reviewer':None,'verification_cases':[],'supersedes':None}
        self.assertTrue(v.is_valid(base))
        self.assertFalse(v.is_valid(dict(base,status='approved')))
        self.assertTrue(v.is_valid(dict(base,status='approved',interpretation='default',evidence=['official'],reviewer='reviewer',verification_cases=['case-1'])))

    def test_semantic_profile_requires_explicit_policies(self):
        v = validator('semantic-profile.schema.json')
        profile = {'profile_id':'synthetic.drg','system':'DRG','version':'0.1','dictionary_match':'exact','count_mode':'unique_codes','unknown_policy':'block','default_rule_policy':'explicit_last','entry_policy':'ordered_first_match','procedure_views':['original'],'phases':['mdc','adrg','drg'],'coverage_edges':[],'fact_providers':['drg.cc_mcc'],'evidence':['synthetic'],'status':'draft'}
        self.assertTrue(v.is_valid(profile))
        self.assertFalse(v.is_valid(dict(profile, unknown_policy='guess')))
        self.assertFalse(v.is_valid(dict(profile, default_rule_policy='implicit')))
        self.assertEqual(validate_profile(profile), [])
        cyclic = dict(profile, coverage_edges=[{'from':'mdc','to':'adrg','relation':'dominates','condition':None},{'from':'adrg','to':'mdc','relation':'fallback','condition':None}])
        self.assertTrue(any('DAG' in e for e in validate_profile(cyclic)))
        package = {'system':'DRG', 'rule_version':'0.1'}
        rules = [{'id':'r1'}]
        self.assertEqual(validate_binding(package, profile, rules, ['drg.cc_mcc']), [])
        self.assertTrue(any('differ' in e for e in validate_binding(dict(package, system='DIP'), profile, rules, ['drg.cc_mcc'])))
        edge_profile = dict(profile, coverage_edges=[{'from':'rule:missing','to':'mdc','relation':'dominates','condition':None}])
        self.assertTrue(any('rule missing' in e for e in validate_binding(package, edge_profile, rules, ['drg.cc_mcc'])))

    def test_artifact_hash_is_deterministic_and_excludes_self_reference(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p/'manifest.json').write_text(json.dumps({'system':'DRG','artifact_hash':'old','x':1}))
            (p/'rules.jsonl').write_text('{"id":"r1"}\n')
            first = artifact_hash(p)
            (p/'manifest.json').write_text(json.dumps({'x':1,'artifact_hash':'new','system':'DRG'}))
            self.assertEqual(first, artifact_hash(p))
            (p/'rules.jsonl').write_text('{"id":"r2"}\n')
            self.assertNotEqual(first, artifact_hash(p))

    def test_package_loader_rejects_missing_or_tampered_package(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); (p/'manifest.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'missing package files'):
                load_package(p)
            (p/'semantic-profile.json').write_text('{}'); (p/'rules.jsonl').write_text('')
            with self.assertRaisesRegex(ValueError, 'invalid manifest'):
                load_package(p)

    def test_package_loader_accepts_hashed_synthetic_package_and_detects_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            profile={'profile_id':'synthetic.dip','system':'DIP','version':'3.0','dictionary_match':'exact','count_mode':'unique_codes','unknown_policy':'block','default_rule_policy':'explicit_last','entry_policy':'ordered_first_match','procedure_views':['original'],'phases':['dip'],'coverage_edges':[],'fact_providers':[],'evidence':['synthetic'],'status':'draft'}
            (p/'semantic-profile.json').write_text(json.dumps(profile))
            rule=json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
            rule.update(id='r1', system='DIP', phase='dip', parent=None,
                        when={'op':'literal','value':True})
            (p/'rules.jsonl').write_text(json.dumps(rule)+'\n')
            package=json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
            package.update({'semantic_profile':'synthetic.dip','artifact_hash':'0'*64})
            (p/'manifest.json').write_text(json.dumps(package))
            package['artifact_hash']=artifact_hash(p)
            (p/'manifest.json').write_text(json.dumps(package))
            self.assertEqual(load_package(p)['artifact_hash'], package['artifact_hash'])
            (p/'rules.jsonl').write_text('{"id":"tampered"}\n')
            with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
                load_package(p)

    def test_group_package_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); profile={'profile_id':'synthetic.drg','system':'DRG','version':'0.1','dictionary_match':'exact','count_mode':'unique_codes','unknown_policy':'block','default_rule_policy':'explicit_last','entry_policy':'ordered_first_match','procedure_views':['original'],'phases':['adrg'],'coverage_edges':[],'fact_providers':['drg.cc_mcc'],'evidence':['synthetic'],'status':'draft'}
            profile['phases'] = ['mdc', 'adrg', 'drg']
            (p/'semantic-profile.json').write_text(json.dumps(profile))
            rule=json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
            root = dict(rule, id='root', phase='mdc', parent=None, when={'op':'literal','value':True}, action={'type':'candidate','target':'synthetic-mdc'})
            terminal = dict(rule, id='terminal', phase='drg', parent='synthetic-group', when={'op':'literal','value':True}, action={'type':'candidate','target':'synthetic-terminal'})
            (p/'sets.json').write_text(json.dumps({'synthetic-operations': ['P']}))
            (p/'rules.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in [root,rule,terminal]))
            (p/'drg-execution-plan.json').write_text(json.dumps({'selection':'ordered_first_match','no_adrg_match':'stop','default_drg_rule_ids':['terminal']}))
            package=json.loads((ROOT/'tests/fixtures/draft-package.json').read_text()); package.update({'system':'DRG','rule_version':'0.1','semantic_profile':'synthetic.drg','artifact_hash':'0'*64, 'code_dictionary_versions': {'diagnosis': 'test-1', 'procedure': 'test-1'}, 'code_dictionary_systems': {'diagnosis': 'synthetic-diagnosis', 'procedure': 'synthetic-procedure'}}); (p/'manifest.json').write_text(json.dumps(package)); package['artifact_hash']=artifact_hash(p); (p/'manifest.json').write_text(json.dumps(package))
            result=group_package(p, dict(CASE, principal_procedure='P'), {'synthetic-operations':{'P'}}, ['drg.cc_mcc'], mode='research')
            self.assertEqual(result['status'],'grouped'); self.assertEqual(result['group'],'synthetic-terminal')
            self.assertEqual(result['details']['adrg'], 'synthetic-group')
            plan_path = p/'drg-execution-plan.json'
            plan = json.loads(plan_path.read_text())
            plan['terminal_outcomes'] = {'terminal': {'status': 'ambiguous', 'reason_code': 'SYNTHETIC_QY'}}
            plan_path.write_text(json.dumps(plan))
            # Execution semantics are part of the package hash, not a request override.
            with self.assertRaisesRegex(ValueError, 'artifact_hash mismatch'):
                group_package(p, dict(CASE, principal_procedure='P'), {'synthetic-operations': {'P'}}, ['drg.cc_mcc'], mode='research')
            package['artifact_hash'] = artifact_hash(p)
            (p/'manifest.json').write_text(json.dumps(package))
            result = group_package(p, dict(CASE, principal_procedure='P'), {'synthetic-operations': {'P'}}, ['drg.cc_mcc'], mode='research')
            self.assertEqual(result['status'], 'ambiguous')
            self.assertIsNone(result['group'])
            self.assertEqual(result['reason_codes'], ['SYNTHETIC_QY'])
            self.assertEqual(result['details']['terminal_target'], 'synthetic-terminal')
            validator('group-result.schema.json').validate(result)
            (p/'drg-execution-plan.json').unlink()
            package['artifact_hash'] = artifact_hash(p)
            (p/'manifest.json').write_text(json.dumps(package))
            with self.assertRaisesRegex(ValueError, 'DRG execution requires'):
                group_package(p, dict(CASE, principal_procedure='P'), {'synthetic-operations':{'P'}}, ['drg.cc_mcc'], mode='research')

    def test_three_valued_runtime_propagates_unknown(self):
        case={'age':None,'principal_diagnosis':'A09'}
        self.assertIs(evaluate({'op':'eq','field':'age','value':1},case,{}), UNKNOWN)
        self.assertIs(evaluate({'op':'all','args':[{'op':'literal','value':True},{'op':'eq','field':'age','value':1}]},case,{}), UNKNOWN)
        self.assertFalse(evaluate({'op':'all','args':[{'op':'literal','value':False},{'op':'eq','field':'age','value':1}]},case,{}))
        self.assertTrue(evaluate({'op':'any','args':[{'op':'literal','value':True},{'op':'eq','field':'age','value':1}]},case,{}))
        self.assertIs(evaluate({'op':'not','arg':{'op':'eq','field':'age','value':1}},case,{}), UNKNOWN)
        self.assertIs(evaluate({'op':'any_in_set','field':'secondary_diagnoses','set':'d'}, {'secondary_diagnoses':['X'],'secondary_diagnoses_complete':False},{'d':{'Y'}}), UNKNOWN)

    def test_runtime_rule_returns_trace_and_candidate(self):
        rule=json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        self.assertEqual(evaluate_rule(rule, {'principal_procedure':'P'}, {'synthetic-operations':{'P'}})['outcome'], 'matched')
        unknown=evaluate_rule(rule, {}, {'synthetic-operations':{'P'}})
        self.assertEqual(unknown['outcome'], 'unknown'); self.assertIn('/case/principal_procedure', unknown['missing_paths'])

    def test_group_rules_resolves_statuses_and_stable_priority(self):
        base=json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        r1=dict(base, id='r1', priority=2, action={'type':'candidate','target':'g1'})
        r2=dict(base, id='r2', priority=1, action={'type':'candidate','target':'g2'})
        self.assertEqual(group_rules([r1], {'principal_procedure':'P'}, {'synthetic-operations':{'P'}})['status'], 'grouped')
        self.assertEqual(group_rules([r1,r2], {'principal_procedure':'P'}, {'synthetic-operations':{'P'}})['status'], 'ambiguous')
        self.assertEqual(group_rules([r1], {}, {'synthetic-operations':{'P'}})['status'], 'insufficient_data')
        self.assertEqual(group_rules([r1], {'principal_procedure':'X'}, {'synthetic-operations':{'P'}})['status'], 'ungrouped')
        result=group_rules([r1,r2], {'principal_procedure':'P'}, {'synthetic-operations':{'P'}})
        self.assertEqual([e['rule_id'] for e in result['trace']], ['r2','r1'])

    def test_build_result_matches_group_result_schema(self):
        rule=json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        decision=group_rules([rule], {'principal_procedure':'P'}, {'synthetic-operations':{'P'}})
        package={'system':'DRG','rule_version':'0.1','package_revision':'synthetic','artifact_hash':'0'*64}
        result=build_result(decision, package)
        self.assertTrue(validator('group-result.schema.json').is_valid(result))
        self.assertEqual(result['status'], 'grouped'); self.assertEqual(result['group'], 'synthetic-group')

    def test_missing_is_unknown_not_zero(self):
        v = validator('medical-case.schema.json')
        self.assertTrue(v.is_valid(CASE))
        self.assertTrue(v.is_valid(dict(CASE, age=None, secondary_diagnoses=None)))
        self.assertFalse(v.is_valid(dict(CASE, age=-1)))
        self.assertFalse(v.is_valid(dict(CASE, age=True)))
        self.assertFalse(v.is_valid(dict(CASE, principal_diagnosis=123)))
        self.assertFalse(v.is_valid(dict(CASE, principal_diagnosis=' A09.0')))

    def test_procedure_completeness(self):
        v = validator('medical-case.schema.json')
        self.assertFalse(v.is_valid(dict(CASE, procedures_complete=True)))
        self.assertFalse(v.is_valid(dict(CASE, procedures_complete=True, principal_procedure=None, secondary_procedures=None)))
        self.assertTrue(v.is_valid(dict(CASE, procedures_complete=True, principal_procedure=None, secondary_procedures=[])))

    def test_dates_and_unknown_fields(self):
        v = validator('medical-case.schema.json')
        self.assertFalse(v.is_valid(dict(CASE, discharge_date='2026-02-30')))
        self.assertFalse(v.is_valid(dict(CASE, guessed_field=1)))
        self.assertFalse(v.is_valid(dict(CASE, discharge_status='1')))

    def test_request_local_reference(self):
        v = validator('group-request.schema.json')
        self.assertTrue(v.is_valid({'system': 'DIP', 'version': '3.0', 'case': CASE}))
        self.assertFalse(v.is_valid({'system': 'OTHER', 'version': '3.0', 'case': CASE}))

    def test_ir_rejects_raw_code_and_unknown_op(self):
        rule = json.loads((ROOT / 'tests/fixtures/synthetic-ir.json').read_text())
        v = validator('rule-ir.schema.json')
        self.assertTrue(v.is_valid(rule))
        for predicate in [{'op': 'python_eval', 'source': '1'}, {'op': 'all', 'args': []}, {'op': 'not'}]:
            self.assertFalse(v.is_valid(dict(rule, when=predicate)))

    def test_release_gate_cannot_be_bypassed_by_flag(self):
        package = json.loads((ROOT / 'tests/fixtures/draft-package.json').read_text())
        v = validator('rule-package.schema.json')
        self.assertTrue(v.is_valid(package))
        self.assertFalse(v.is_valid(dict(package, production_ready=True)))

    def test_non_grouped_has_no_group_and_trace_unknown_is_null(self):
        result = json.loads((ROOT / 'tests/fixtures/synthetic-result.json').read_text())
        v = validator('group-result.schema.json')
        self.assertTrue(v.is_valid(result))
        self.assertFalse(v.is_valid(dict(result, group='invented')))
        altered = copy.deepcopy(result)
        altered['trace'][0]['matched'] = False
        self.assertFalse(v.is_valid(altered))


if __name__ == '__main__':
    unittest.main()
