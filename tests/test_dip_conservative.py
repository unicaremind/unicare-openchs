"""Explicit conservative research hypotheses exercised at real package boundaries."""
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
from case_adapter import adapt_case
from dip_audit_io import read_audit_rows
from dip_conservative import ConservativeProvider, compile_data, canonical_hash, FIELD, PROVIDER, SHEET, CONDITIONAL_ROOTS
from dip_mixed_expression import row_hash
from dip_table_compiler import lower_table, is_table_row
from dip_engine import group_dip
from load_package import group_package, load_package, _group_loaded
from dip_compiler import compile_early
from runtime import evaluate


class ConservativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows, _ = read_audit_rows(ROOT/'docs/rule-analysis/audit/rows.jsonl',
                                 lambda r:is_table_row(r) or r['source']['sheet'] in (SHEET, '一、先期分组'))
        cls.core = {r['raw']['A']+r['raw']['B']:r for r in rows if is_table_row(r)}
        cls.operations = [r for r in rows if r['source']['sheet']==SHEET and r['kind']=='eligibility_rule']
        cls.early_ventilator = next(r for r in rows if r['source']['sheet']=='一、先期分组'
                                   and r['source']['row']==17)
        cls.base = json.loads((ROOT/'docs/rule-analysis/dip-related-blank-policy.draft.json').read_text())
        cls.table_policy = dict(cls.base, principal_blank='conservative_treatment')
        cls.data = compile_data([r for r in cls.operations if r['raw']['A'] in
                                {'00.0100','00.3101','44.1300x001'}], cls.base['source_sha256'])
        cls.policy = cls.policy_for(cls.data)

    @staticmethod
    def policy_for(data):
        return {'status':'draft','source_sha256':data['source_sha256'],'data_sha256':canonical_hash(data),
                'procedure_code_system':'synthetic','procedure_code_system_version':'conservative-test',
                'scope':'all_procedures','matching':'exact','unlisted':'nonconservative',
                'restricted_or_conditional':'unknown','incomplete':'unknown',
                'evidence':['Synthetic research assumption; source subset is not a complete official package.']}

    def case(self, principal=None, secondary=None, complete=True):
        return {'principal_diagnosis':'A40','principal_procedure':principal,
                'secondary_procedures':[] if secondary is None else secondary,'procedures_complete':complete,
                'diagnosis_code_system':'synthetic','diagnosis_code_system_version':'conservative-test',
                'procedure_code_system':'synthetic','procedure_code_system_version':'conservative-test'}

    def test_all_source_actions_are_classified_without_converting_restricted_rows(self):
        data = compile_data(self.operations,self.base['source_sha256'])
        provider = ConservativeProvider(data,self.policy_for(data))
        self.assertEqual(len(provider.entries),4111)
        self.assertEqual(provider.counts,{'conservative':4017,'restricted_principal':87,'conditional_principal':7})
        self.assertNotIn('96.7101',provider.entries)

    def test_complete_incomplete_and_unresolved_actions_preserve_original_case(self):
        provider = ConservativeProvider(self.data,self.policy)
        for principal,secondary,complete,expected in [
            (None,[],True,True),('00.0100',[],True,True),(None,['00.0100'],True,True),
            ('00.0100',['00.0100'],True,True),(None,[],False,None),('00.0100',[],False,None),
            ('96.7101',[],True,False),('00.0100',['96.7101'],True,False),
            ('00.0100',['96.7101'],False,False),('00.3101',[],True,None),
            (None,['00.3101'],True,None),('44.1300x001',[],True,None),
            ('96.7101',['00.3101'],False,False),('00.0100x999',[],True,False),
        ]:
            with self.subTest(principal=principal,secondary=secondary,complete=complete):
                facts=adapt_case(self.case(principal,secondary,complete));original=copy.deepcopy(facts)
                result=provider.compute(facts)
                self.assertIs(result['value'],expected)
                self.assertEqual(facts,original)
        conditional=provider.compute(adapt_case(self.case('44.1300x001')))
        self.assertIn('DIP_OPERATION_ACTION_UNRESOLVED',conditional['reason_codes'])
        self.assertIn('/policy/dip-conservative/restricted_or_conditional',conditional['missing_paths'])
        # Classification must not suppress an original principal-operation predicate.
        facts=adapt_case(dict(self.case('44.1300x001'),principal_diagnosis='A09.0'))
        provider.compute(facts)
        candidate=lower_table(self.core['BX20'],dict(self.base,diagnosis_match='exact'))
        self.assertIs(evaluate(candidate['ir']['when'],facts,candidate['sets']),True)

    def test_hashes_provenance_unsupported_actions_and_data_copy(self):
        for mutation,pattern in [
            (lambda d:d['rows'][0]['raw'].update(C='invented action'),'row hash'),
            (lambda d:d['rows'][0]['source'].update(cells=['A999','B999','C999']),'provenance'),
            (lambda d:d['rows'].append(copy.deepcopy(d['rows'][0])),'duplicate'),
        ]:
            data=copy.deepcopy(self.data);mutation(data)
            with self.subTest(pattern=pattern),self.assertRaisesRegex(ValueError,pattern):
                ConservativeProvider(data,self.policy_for(data))
        data=copy.deepcopy(self.data);data['rows'][0]['raw']['C']='invented action'
        data['rows'][0]['source_row_sha256']=row_hash(data['rows'][0]['raw'])
        with self.assertRaisesRegex(ValueError,'unsupported conservative source action'):
            ConservativeProvider(data,self.policy_for(data))
        data=copy.deepcopy(self.data);data['rows'].pop()
        with self.assertRaisesRegex(ValueError,'data hash'):
            ConservativeProvider(data,self.policy)
        for key,value in [('matching','descendant'),('scope','principal_only'),
                          ('restricted_or_conditional','ignore'),('status','verified')]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                ConservativeProvider(self.data,dict(self.policy,**{key:value}))
        data,policy=copy.deepcopy(self.data),copy.deepcopy(self.policy)
        provider=ConservativeProvider(data,policy)
        data['rows'].clear();policy['scope']='changed'
        result=provider.compute(adapt_case(self.case('00.0100')))
        result['evidence'][0]['source']['cells'].clear()
        self.assertTrue(provider.compute(adapt_case(self.case('00.0100')))['evidence'][0]['source']['cells'])

    def test_evidence_limits_do_not_hide_later_effective_operation(self):
        provider=ConservativeProvider(self.data,self.policy)
        secondary=['00.0100']*140+['96.7101']
        result=provider.compute(adapt_case(self.case(None,secondary)))
        self.assertIs(result['value'],False)
        self.assertEqual(len(result['evidence']),128)
        self.assertTrue(result['evidence_truncated'])
        self.assertEqual(result['classification_counts']['nonconservative'],1)
        with patch('dip_conservative.MAX_ROWS',2),self.assertRaisesRegex(ValueError,'envelope'):
            ConservativeProvider(self.data,self.policy)
        with patch('dip_conservative.MAX_PROCEDURES',1),self.assertRaisesRegex(ValueError,'procedure limit'):
            provider.compute(adapt_case(self.case('00.0100',['00.0100'])))

    def test_direct_execution_rejects_malformed_original_operation_codes(self):
        from test_dip_engine import rule, profile, TRUE
        provider=ConservativeProvider(self.data,self.policy)
        candidate=rule('synthetic-match',TRUE)
        candidate['source']['sha256']=self.policy['source_sha256']
        policy=profile();policy['fact_providers']=[PROVIDER]
        for field in ('principal_procedure','secondary_procedures'):
            for code in ('',' ','00.3101 ','00.3101\n','00.\t3101','\u300000.3101','x'*129,False):
                with self.subTest(field=field,code=code):
                    case=self.case('00.0100')
                    case[field]=code if field=='principal_procedure' else [code]
                    # Both boundaries must reject these values rather than
                    # turn them into negative list evidence.
                    with self.assertRaisesRegex(ValueError,'invalid MedicalCase'):
                        adapt_case(case)
                    original=copy.deepcopy(case)
                    with patch('dip_engine.evaluate_rule',side_effect=AssertionError('must not evaluate')):
                        with self.assertRaisesRegex(ValueError,'validated original procedures'):
                            group_dip([candidate],case,{},policy,conservative_provider=provider)
                    self.assertEqual(case,original)
        # Unknown but structurally valid codes are still allowed: validation
        # does not assert dictionary membership or silently trim input.
        result=group_dip([candidate],self.case('x'*128),{},policy,conservative_provider=provider)
        self.assertEqual(result['group'],'synthetic-match')

    def condition_configuration(self):
        policy = dict(self.policy, principal_condition={
            'matching':'explicit_diagnosis_closures', 'code_system':'synthetic',
            'version':'conservative-test'})
        dictionary = {'diagnosis':{'code_system':'synthetic', 'version':'conservative-test',
                                  'closures':{root:[root] for root in CONDITIONAL_ROOTS}}}
        dictionary['diagnosis']['closures']['A09'].append('A09.0')
        dictionary['diagnosis']['closures']['K93'].append('K93.999')
        return policy, dictionary

    def test_source_condition_matches_only_explicit_dictionary_members(self):
        policy,dictionary = self.condition_configuration()
        provider = ConservativeProvider(self.data,policy,dictionary)
        self.assertEqual(len(CONDITIONAL_ROOTS),101)
        for diagnosis,expected in [('A00',True),('A09.0',True),('C15',True),('C26',True),
                                   ('D01',True),('D12',True),('D13',True),('D37',True),
                                   ('I85',True),('K20',True),('K93.999',True),
                                   ('A10',False),('C14',False),('C27',False),('K19',False),
                                   ('K94',False),('A09.999',False),('A40',False)]:
            with self.subTest(diagnosis=diagnosis):
                facts=adapt_case(dict(self.case('44.1300x001'),principal_diagnosis=diagnosis))
                original=copy.deepcopy(facts);result=provider.compute(facts)
                self.assertIs(result['principal_admissibility']['value'],expected)
                self.assertIsNone(result['value'])  # Neither branch implies conservative treatment.
                self.assertFalse(result['principal_admissibility']['action_applied'])
                self.assertEqual(facts,original)
        facts=adapt_case(self.case('44.1300x001'));facts.pop('principal_diagnosis')
        self.assertIsNone(provider.compute(facts)['principal_admissibility']['value'])
        # Snapshots cannot be changed by mutating caller dictionaries.
        dictionary['diagnosis']['closures']['A09'].append('A09.999')
        facts=adapt_case(dict(self.case('44.1300x001'),principal_diagnosis='A09.999'))
        self.assertFalse(provider.compute(facts)['principal_admissibility']['value'])

    def test_all_restricted_and_conditional_rows_preserve_position_and_unresolved_actions(self):
        data=compile_data(self.operations,self.base['source_sha256'])
        policy,dictionary=self.condition_configuration();policy['data_sha256']=canonical_hash(data)
        provider=ConservativeProvider(data,policy,dictionary)
        for row in self.operations:
            code=row['raw']['A'];action=provider.entries[code]['action']
            if action=='conservative':continue
            with self.subTest(code=code):
                for principal,secondary in [(code,[]),(None,[code])]:
                    facts=adapt_case(dict(self.case(principal,secondary),principal_diagnosis='A09.0'))
                    result=provider.compute(facts)
                    self.assertIsNone(result['value'])
                    expected=None if principal is None else action=='conditional_principal'
                    self.assertIs(result['principal_admissibility']['value'],expected)
                    self.assertIs(result['evidence'][0]['principal_restriction_applies'],principal is not None)

    def test_condition_configuration_fails_closed(self):
        policy,dictionary=self.condition_configuration()
        for root in CONDITIONAL_ROOTS:
            incomplete=copy.deepcopy(dictionary);del incomplete['diagnosis']['closures'][root]
            with self.subTest(root=root),self.assertRaisesRegex(ValueError,'missing dictionary closure'):
                ConservativeProvider(self.data,policy,incomplete)
        for key in ('code_system','version'):
            bad=copy.deepcopy(dictionary);bad['diagnosis'][key]='other'
            with self.assertRaisesRegex(ValueError,'diagnosis dictionary mismatch'):
                ConservativeProvider(self.data,policy,bad)
        provider=ConservativeProvider(self.data,policy,dictionary)
        for key in ('diagnosis_code_system','diagnosis_code_system_version'):
            facts=adapt_case(self.case('44.1300x001'));facts[key]='other'
            with self.assertRaisesRegex(ValueError,'case diagnosis dictionary mismatch'):
                provider.compute(facts)

    def test_condition_diagnostics_through_public_package(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);self.package(path)
            policy,dictionary=self.condition_configuration()
            dictionary['diagnosis']['closures']['A40']=['A40']
            (path/'dip-conservative-policy.json').write_text(json.dumps(policy))
            (path/'dictionaries.json').write_text(json.dumps(dictionary));self.rehash(path)
            result=self.run_case(path,self.case('44.1300x001'))
            self.assertEqual(result['status'],'insufficient_data')
            assessment=result['details']['dip_conservative']['principal_admissibility']
            self.assertIs(assessment['value'],False)
            self.assertEqual(assessment['dictionary_sha256'],canonical_hash(dictionary['diagnosis']))
            # The condition dictionary is required at load time even for unrelated cases.
            del dictionary['diagnosis']['closures']['A00']
            (path/'dictionaries.json').write_text(json.dumps(dictionary));self.rehash(path)
            with patch('load_package.adapt_case',side_effect=AssertionError('must not adapt')):
                with self.assertRaisesRegex(ValueError,'missing dictionary closure'):
                    self.run_case(path,{})

    def source_merged_package(self,path):
        self.package(path)
        candidate=lower_table(self.core['BX20'],dict(self.base,diagnosis_match='exact'))
        (path/'rules.jsonl').write_text(json.dumps(candidate['ir'])+'\n')
        (path/'sets.json').write_text(json.dumps(candidate['sets']))
        profile=json.loads((path/'semantic-profile.json').read_text())
        profile['phases']=[candidate['ir']['phase']]
        (path/'semantic-profile.json').write_text(json.dumps(profile));self.rehash(path)
        return candidate['ir']['action']['target']

    def test_declared_provider_checks_actual_merged_candidate_without_conservative_predicate(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);target=self.source_merged_package(path)
            case=dict(self.case('44.1300x001'),principal_diagnosis='A09.0')
            original=copy.deepcopy(case)
            result=self.run_case(path,case,trace_limit=0)
            self.assertEqual((result['status'],result['group']),('insufficient_data',None))
            self.assertEqual(result['details']['candidates'],[target])
            gate=result['details']['dip_conservative']['principal_review_gate']
            self.assertEqual((gate['candidate_status'],gate['candidate_group']),('grouped',target))
            self.assertTrue(gate['blocked'])
            self.assertIn('DIP_PRINCIPAL_OPERATION_REVIEW_REQUIRED',result['reason_codes'])
            self.assertIn('/policy/dip-conservative/principal_condition',result['details']['missing_paths'])
            self.assertEqual(case,original)
            # Explicit complete synthetic closures now establish the condition.
            policy,dictionary=self.condition_configuration()
            (path/'dip-conservative-policy.json').write_text(json.dumps(policy))
            (path/'dictionaries.json').write_text(json.dumps(dictionary));self.rehash(path)
            result=self.run_case(path,case)
            self.assertEqual((result['status'],result['group']),('grouped',target))
            self.assertFalse(result['details']['dip_conservative']['principal_review_gate']['blocked'])
            # A category prefix alone cannot establish the condition.
            dictionary['diagnosis']['closures']['A09'].remove('A09.0')
            (path/'dictionaries.json').write_text(json.dumps(dictionary));self.rehash(path)
            result=self.run_case(path,case)
            self.assertEqual(result['status'],'insufficient_data')
            self.assertFalse(result['details']['dip_conservative']['principal_admissibility']['value'])

    def test_operation_review_rejects_other_source_even_without_fact_predicate(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);self.source_merged_package(path)
            loaded=load_package(path,registered_fact_providers=(PROVIDER,))
            other_source='f'*64
            rules=copy.deepcopy(loaded['rules']);rules[0]['source']['sha256']=other_source
            facts=adapt_case(dict(self.case('44.1300x001'),principal_diagnosis='A09.0'))
            with patch.object(loaded['dip_conservative'],'compute',side_effect=AssertionError('must not compute')):
                with self.assertRaisesRegex(ValueError,'conservative.*source'):
                    group_dip(rules,facts,loaded['sets'],loaded['profile'],loaded['dictionaries'],
                              conservative_provider=loaded['dip_conservative'])
            # Listing both sources in the manifest does not authorize using one
            # workbook's operation policy for the other workbook's candidates.
            (path/'rules.jsonl').write_text(json.dumps(rules[0])+'\n')
            manifest=json.loads((path/'manifest.json').read_text())
            manifest['source_sha256'].append(other_source)
            (path/'manifest.json').write_text(json.dumps(manifest));self.rehash(path)
            with patch('load_package.adapt_case',side_effect=AssertionError('must not adapt')):
                with self.assertRaisesRegex(ValueError,'conservative.*source'):
                    self.run_case(path,{})

    def test_dominance_and_other_operations_cannot_waive_principal_review(self):
        from test_dip_engine import rule, profile, edge, TRUE
        provider=ConservativeProvider(self.data,self.policy)
        rules=[rule('specific',TRUE),rule('broad',{'op':'eq','field':FIELD,'value':True},'basic')]
        for candidate in rules:
            candidate['source']['sha256']=self.policy['source_sha256']
        policy=profile([edge('rule:specific','rule:broad')]);policy['fact_providers']=[PROVIDER]
        for principal in ('00.3101','44.1300x001'):
            for secondary in ([],['96.7101']):
                with self.subTest(principal=principal,secondary=secondary):
                    facts=adapt_case(self.case(principal,secondary));facts[FIELD]=True
                    result=group_dip(rules,facts,{},policy,conservative_provider=provider)
                    self.assertEqual((result['status'],result['group']),('insufficient_data',None))
                    self.assertEqual(result['candidates'],['specific'])
                    self.assertEqual(result['candidate_resolution']['winner_rule_ids'],['specific'])
                    self.assertTrue(result['fact_details']['dip_conservative']['principal_review_gate']['blocked'])
        # Secondary restricted codes are not mistaken for principal restrictions.
        result=group_dip(rules,adapt_case(self.case('96.7101',['00.3101'])),{},policy,
                         conservative_provider=provider)
        self.assertEqual(result['group'],'specific')
        self.assertFalse(result['fact_details']['dip_conservative']['principal_review_gate']['blocked'])
        with self.assertRaisesRegex(ValueError,'source data and explicit policy'):
            group_dip([rules[0]],adapt_case(self.case()),{},dict(policy,coverage_edges=[]))
        with self.assertRaisesRegex(ValueError,'must be declared'):
            group_dip([rules[0]],adapt_case(self.case()),{},profile(),conservative_provider=provider)

    def test_missing_principal_review_cannot_be_waived_by_secondary_candidate(self):
        # Synthetic candidate isolates the review boundary through the public
        # package entry; this is not a new interpretation of a workbook row.
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);self.package(path)
            rules=[json.loads(line) for line in (path/'rules.jsonl').read_text().splitlines()]
            rules[0]['when']={'op':'any_in_set','field':'secondary_procedures','set':'synthetic-secondary'}
            sets=json.loads((path/'sets.json').read_text());sets['synthetic-secondary']=['96.7101']
            (path/'sets.json').write_text(json.dumps(sets))
            (path/'rules.jsonl').write_text(json.dumps(rules[0])+'\n');self.rehash(path)
            target=rules[0]['action']['target']
            for omit_principal in (False,True):
                for omit_complete in (False,True):
                    with self.subTest(omit_principal=omit_principal,omit_complete=omit_complete):
                        case=self.case(None,['96.7101'],False)
                        if omit_principal:case.pop('principal_procedure')
                        if omit_complete:case.pop('procedures_complete')
                        original=copy.deepcopy(case)
                        result=self.run_case(path,case,trace_limit=0)
                        self.assertEqual((result['status'],result['group']),('insufficient_data',None))
                        self.assertEqual(result['details']['candidates'],[target])
                        gate=result['details']['dip_conservative']['principal_review_gate']
                        self.assertTrue(gate['blocked'])
                        self.assertEqual((gate['candidate_status'],gate['candidate_group']),('grouped',target))
                        self.assertEqual(gate['missing_paths'],
                                         ['/case/principal_procedure','/case/procedures_complete'])
                        self.assertIn('DIP_PRINCIPAL_OPERATION_REVIEW_REQUIRED',result['reason_codes'])
                        self.assertEqual(case,original)
            # Explicit absence in complete data and a known unrestricted
            # principal in partial data do not require this missing-input gate.
            for principal,complete in ((None,True),('96.7101',False)):
                with self.subTest(principal=principal,complete=complete):
                    result=self.run_case(path,self.case(principal,['96.7101'],complete))
                    self.assertEqual((result['status'],result['group']),('grouped',target))
                    self.assertFalse(result['details']['dip_conservative']['principal_review_gate']['blocked'])

    def package(self,path):
        candidates=[lower_table(self.core[k],self.table_policy) for k in ('JC1876','JC1877')]
        profile={'profile_id':'conservative-test','system':'DIP','version':'3.0','dictionary_match':'profile_defined',
                 'count_mode':'unique_codes','unknown_policy':'block','default_rule_policy':'explicit_last',
                 'entry_policy':'profile_defined','procedure_views':['original'],'phases':['basic'],
                 'coverage_edges':[],'fact_providers':[PROVIDER],'status':'draft','evidence':['Synthetic local pair.']}
        dictionary={'diagnosis':{'code_system':'synthetic','version':'conservative-test','closures':{'A40':['A40']}}}
        documents={'semantic-profile.json':profile,'dictionaries.json':dictionary,
                   'dip-table-policy.json':self.table_policy,'dip-conservative-data.json':self.data,
                   'dip-conservative-policy.json':self.policy,
                   'sets.json':{k:v for c in candidates for k,v in c['sets'].items()}}
        for name,value in documents.items():(path/name).write_text(json.dumps(value))
        (path/'rules.jsonl').write_text(''.join(json.dumps(c['ir'])+'\n' for c in candidates))
        manifest=json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
        manifest.update(semantic_profile='conservative-test',source_sha256=[self.base['source_sha256']],
                        code_dictionary_versions={'diagnosis':'conservative-test','procedure':'conservative-test'},
                        code_dictionary_systems={'diagnosis':'synthetic','procedure':'synthetic'})
        (path/'manifest.json').write_text(json.dumps(manifest));self.rehash(path)
        return [c['ir']['action']['target'] for c in candidates]

    @staticmethod
    def rehash(path):
        manifest=json.loads((path/'manifest.json').read_text());manifest['artifact_hash']=artifact_hash(path)
        (path/'manifest.json').write_text(json.dumps(manifest))

    def run_case(self,path,case,**kwargs):
        return group_package(path,case,registered_fact_providers=(PROVIDER,),mode='research',**kwargs)

    def test_actual_basic_source_pair_through_public_package(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);specific,broad=self.package(path)
            for case,status,target in [
                (self.case(), 'grouped',broad),
                (self.case('00.0100'), 'grouped',broad),
                (self.case(None,['00.0100']), 'grouped',broad),
                (self.case('96.7101'), 'grouped',specific),
                (self.case('00.0100',['96.7101']), 'ungrouped',None),
                (self.case('00.0100',[],False), 'insufficient_data',None),
                (self.case('00.3101'), 'insufficient_data',None),
                (self.case('44.1300x001'), 'insufficient_data',None),
            ]:
                with self.subTest(case=case):
                    original=copy.deepcopy(case);result=self.run_case(path,case)
                    self.assertEqual((result['status'],result['group']),(status,target))
                    self.assertEqual(case,original)
                    self.assertFalse(result['details']['dip_conservative']['production_ready'])
            unknown=self.run_case(path,self.case('44.1300x001'))
            self.assertIn('/policy/dip-conservative/restricted_or_conditional',unknown['details']['missing_paths'])
            with self.assertRaisesRegex(ValueError,'production execution requires'):
                group_package(path,self.case(),registered_fact_providers=(PROVIDER,))
            with self.assertRaisesRegex(ValueError,'unregistered fact provider'):
                group_package(path,self.case(),mode='research')

    def test_missing_configuration_forged_facts_and_identity_fail_before_case(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);self.package(path)
            loaded=load_package(path,registered_fact_providers=(PROVIDER,))
            facts=adapt_case(self.case('96.7101'));facts[FIELD]=True
            with self.assertRaisesRegex(ValueError,'source data and explicit policy'):
                group_dip(loaded['rules'],facts,loaded['sets'],loaded['profile'],loaded['dictionaries'])
            result=group_dip(loaded['rules'],facts,loaded['sets'],loaded['profile'],loaded['dictionaries'],
                             conservative_provider=loaded['dip_conservative'])
            self.assertIs(result['fact_details']['dip_conservative']['value'],False)
            for name in ['dip-conservative-data.json','dip-conservative-policy.json']:
                content=(path/name).read_bytes();(path/name).unlink();self.rehash(path)
                with patch('load_package.adapt_case',side_effect=AssertionError('must not adapt')):
                    with self.assertRaisesRegex(ValueError,'requires data and explicit policy'):
                        self.run_case(path,{})
                (path/name).write_bytes(content);self.rehash(path)
            policy=copy.deepcopy(self.policy);policy['procedure_code_system_version']='other'
            (path/'dip-conservative-policy.json').write_text(json.dumps(policy));self.rehash(path)
            with self.assertRaisesRegex(ValueError,'dictionary differs from manifest'):
                self.run_case(path,{})

    def test_conservative_policy_blocks_production_without_table_attachment(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);self.package(path)
            (path/'dip-table-policy.json').unlink()
            manifest=json.loads((path/'manifest.json').read_text())
            manifest.update(status='verified',production_ready=True,effective_from='2026-01-01',
                            review_evidence=['synthetic-test'],code_license='synthetic-test',rules_license='synthetic-test')
            manifest['gates']={k:True for k in manifest['gates']}
            profile=json.loads((path/'semantic-profile.json').read_text());profile['status']='verified'
            (path/'manifest.json').write_text(json.dumps(manifest))
            (path/'semantic-profile.json').write_text(json.dumps(profile));self.rehash(path)
            with self.assertRaisesRegex(ValueError,'draft DIP conservative policies'):
                group_package(path,self.case(),registered_fact_providers=(PROVIDER,))

    def test_full_source_data_through_public_package_and_truncated_evidence(self):
        data=compile_data(self.operations,self.base['source_sha256']);policy=self.policy_for(data)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);_,broad=self.package(path)
            (path/'dip-conservative-data.json').write_text(json.dumps(data))
            (path/'dip-conservative-policy.json').write_text(json.dumps(policy));self.rehash(path)
            conservative=[r['raw']['A'] for r in self.operations
                          if r['raw']['C']=='按保守治疗入组' and r['raw']['A']!='00.0100']
            case=self.case('00.0100',conservative)
            result=self.run_case(path,case)
            self.assertEqual(result['group'],broad)
            self.assertEqual(result['details']['dip_conservative']['classification_counts'],{'conservative':4017})
            self.assertTrue(result['details']['dip_conservative']['evidence_truncated'])
            case['secondary_procedures'].append('96.7101')
            result=self.run_case(path,case)
            self.assertEqual(result['status'],'ungrouped')
            self.assertIs(result['details']['dip_conservative']['value'],False)

    def early_review_package(self, path, *, condition=False):
        self.package(path)
        candidate = compile_early(self.early_ventilator)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate['interpretation']['scope'], 'all_procedures')
        data = compile_data(self.operations, self.base['source_sha256'])
        policy = self.policy_for(data)
        documents = {'dip-conservative-data.json': data, 'dip-conservative-policy.json': policy,
                     'sets.json': candidate['sets']}
        if condition:
            conditional_policy, dictionary = self.condition_configuration()
            policy['principal_condition'] = conditional_policy['principal_condition']
            documents['dictionaries.json'] = dictionary
        profile = json.loads((path/'semantic-profile.json').read_text())
        profile['phases'] = ['early']
        documents['semantic-profile.json'] = profile
        for name, document in documents.items():
            (path/name).write_text(json.dumps(document))
        (path/'rules.jsonl').write_text(json.dumps(candidate['ir'])+'\n')
        self.rehash(path)
        return candidate['ir']['action']['target']

    def test_all_94_source_actions_gate_real_early_candidate_by_principal_position(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory);target = self.early_review_package(path)
            # Both public single-case and cached batch entry points use this
            # same validated package. Synthetic cases are not clinical gold.
            loaded = load_package(path, registered_fact_providers=(PROVIDER,))
            source_rows = [row for row in self.operations if row['raw']['C'] != '按保守治疗入组']
            self.assertEqual(len(source_rows), 94)
            for row in source_rows:
                code = row['raw']['A']
                for principal_position in (True, False):
                    with self.subTest(code=code, principal_position=principal_position):
                        case = (self.case(code, ['96.7201']) if principal_position
                                else self.case('96.7201', [code]))
                        original = copy.deepcopy(case)
                        result = _group_loaded(loaded, case, mode='research', trace_limit=0)
                        assessment = result['details']['dip_conservative']
                        gate = assessment['principal_review_gate']
                        self.assertEqual(result['details']['candidates'], [target])
                        self.assertEqual((gate['candidate_status'], gate['candidate_group']), ('grouped', target))
                        self.assertEqual(gate['blocked'], principal_position)
                        self.assertEqual((result['status'], result['group']),
                                         ('insufficient_data', None) if principal_position else ('grouped', target))
                        evidence = next(item for item in assessment['evidence'] if 'source' in item)
                        self.assertEqual(evidence['source'], row['source'])
                        self.assertEqual(evidence['source_row_sha256'], row_hash(row['raw']))
                        self.assertEqual(evidence['principal_restriction_applies'], principal_position)
                        self.assertFalse(assessment['principal_admissibility']['action_applied'])
                        self.assertEqual(case, original)
            for case in (self.case('00.3101', ['96.7201']), self.case('96.7201', ['00.3101'])):
                self.assertEqual(self.run_case(path, case, trace_limit=0),
                                 _group_loaded(loaded, case, mode='research', trace_limit=0))

    def test_early_candidate_condition_and_missing_principal_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory);target = self.early_review_package(path, condition=True)
            loaded = load_package(path, registered_fact_providers=(PROVIDER,))
            conditional = [row for row in self.operations
                           if loaded['dip_conservative'].entries[row['raw']['A']]['action']=='conditional_principal']
            self.assertEqual(len(conditional), 7)
            for row in conditional:
                for diagnosis, passed in (('A09.0', True), ('A40', False)):
                    with self.subTest(code=row['raw']['A'], diagnosis=diagnosis):
                        case = dict(self.case(row['raw']['A'], ['96.7201']), principal_diagnosis=diagnosis)
                        result = _group_loaded(loaded, case, mode='research')
                        assessment = result['details']['dip_conservative']
                        self.assertIs(assessment['principal_admissibility']['value'], passed)
                        self.assertEqual((result['status'], result['group']),
                                         ('grouped', target) if passed else ('insufficient_data', None))
                        self.assertFalse(assessment['principal_admissibility']['action_applied'])
            for complete in (True, False):
                with self.subTest(complete=complete):
                    result = _group_loaded(loaded, self.case(None, ['96.7201'], complete), mode='research')
                    self.assertEqual(result['details']['candidates'], [target])
                    self.assertEqual((result['status'], result['group']),
                                     ('grouped', target) if complete else ('insufficient_data', None))

    def test_all_reviewed_references_are_reachable_and_gate_only_the_principal_position(self):
        from test_dip_engine import profile
        report = json.loads((ROOT/'docs/rule-analysis/dip-operation-review.json').read_text())
        self.assertEqual(report['source_sha256'], self.base['source_sha256'])
        data = compile_data(self.operations, self.base['source_sha256'])
        self.assertEqual(report['operation_data_sha256'], canonical_hash(data))
        provider = ConservativeProvider(data, self.policy_for(data))
        core = {row['id']: row for row in self.core.values()}
        reviewed = {review['code']: review for review in report['reviews']}
        compiled, checked, codes = {}, 0, set()
        secondary_checked, secondary_blocked = 0, []
        for review in report['reviews']:
            for reference in review['references']:
                code, row_id = review['code'], reference['core']['id']
                field = reference['field']
                with self.subTest(code=code, row_id=row_id, field=field):
                    row = core[row_id]
                    self.assertEqual(reference['core']['source_row_sha256'], row_hash(row['raw']))
                    self.assertEqual(reference['core']['source'], row['source'])
                    self.assertEqual(reference['core']['raw'], row['raw'])
                    if row_id not in compiled:
                        # Exact matching is an explicit synthetic witness
                        # assumption, not a certified diagnosis dictionary.
                        compiled[row_id] = lower_table(row, dict(self.table_policy, diagnosis_match='exact'))
                    candidate = compiled[row_id]
                    members = {'principal_diagnosis': set(), 'principal_procedure': set(),
                               'secondary_procedures': set()}
                    stack = [candidate['ir']['when']]
                    while stack:
                        expression = stack.pop()
                        if expression['op'] in ('all', 'any'):
                            stack.extend(expression['args'])
                        elif expression['op'] in ('in_set', 'any_in_set'):
                            members[expression['field']].update(candidate['sets'][expression['set']])
                        else:
                            self.assertEqual(expression, {'op': 'literal', 'value': True})
                    self.assertIn(field, ('principal_procedure', 'secondary_procedures'))
                    self.assertIn(code, members[field])
                    self.assertTrue(members['principal_diagnosis'])
                    primary_codes = sorted(members['principal_procedure'])
                    # Isolate secondary-position evidence where the source
                    # permits it. BX979 has only conditional primary 45.2501;
                    # that separate primary gate must remain in force.
                    principal = (code if field == 'principal_procedure' else
                                 next((item for item in primary_codes if item not in reviewed), primary_codes[0]))
                    expected_block = principal in reviewed
                    case = dict(self.case(principal, sorted(members['secondary_procedures'])),
                                principal_diagnosis=sorted(members['principal_diagnosis'])[0])
                    facts = adapt_case(case);original = copy.deepcopy(facts)
                    config = profile();config['phases'] = [candidate['ir']['phase']]
                    baseline = group_dip([candidate['ir']], facts, candidate['sets'], config)
                    target = candidate['ir']['action']['target']
                    self.assertEqual((baseline['status'], baseline['group']), ('grouped', target))
                    config['fact_providers'] = [PROVIDER]
                    result = group_dip([candidate['ir']], facts, candidate['sets'], config,
                                       conservative_provider=provider)
                    self.assertEqual((result['status'], result['group']),
                                     ('insufficient_data', None) if expected_block else ('grouped', target))
                    self.assertEqual(result['candidates'], [target])
                    self.assertEqual(result['trace'], baseline['trace'])
                    self.assertEqual(result['candidate_resolution'], baseline['candidate_resolution'])
                    assessment = result['fact_details']['dip_conservative']
                    self.assertEqual(assessment['principal_review_gate']['blocked'], expected_block)
                    if expected_block:
                        self.assertEqual(assessment['principal_admissibility']['reason'],
                                         'CONDITIONAL_DIAGNOSIS_DICTIONARY_NOT_CONFIGURED')
                        self.assertEqual(assessment['principal_admissibility']['source'],
                                         reviewed[principal]['operation']['source'])
                        self.assertIn('/policy/dip-conservative/principal_condition', result['missing_paths'])
                    if field == 'secondary_procedures':
                        secondary_checked += 1
                        evidence = assessment['evidence'][1 + case['secondary_procedures'].index(code)]
                        self.assertFalse(evidence['principal_restriction_applies'])
                        self.assertEqual(evidence['source'], review['operation']['source'])
                        if expected_block:
                            secondary_blocked.append((code, row['raw']['A']+row['raw']['B'], principal))
                    self.assertEqual(facts, original)
                    checked += 1;codes.add(code)
        self.assertEqual(checked, 173)
        self.assertEqual(len(codes), 14)
        self.assertEqual(secondary_checked, 58)
        self.assertEqual(secondary_blocked, [('44.1300x001', 'BX979', '45.2501')])


if __name__=='__main__':unittest.main()
