"""Synthetic cross-MDC, set-boundary and count witnesses; no expected gold labels."""
import argparse
import json
from pathlib import Path


def generate(directory):
    sets = json.loads((directory/'all-mdc/package/sets.json').read_text())
    cases = []
    def add(key, **changes):
        case = {'age':45, 'age_days':16425, 'birth_weight':3000, 'sex':'male',
            'principal_diagnosis':'J18.900', 'secondary_diagnoses':[], 'principal_procedure':None,
            'secondary_procedures':[], 'procedures_complete':True,
            'diagnosis_code_system':'research-input', 'diagnosis_code_system_version':'unverified',
            'procedure_code_system':'research-input', 'procedure_code_system_version':'unverified'}
        case.update(changes)
        cases.append({'id':key,'case':case,'synthetic_only':True,'comparison':'complete'})
    for letter in 'BCDEFGHIJKLMNOQRSTUVWXY':
        for i, code in enumerate([sets['DI_'+letter+'00'][0],sets['DI_'+letter+'00'][-1]]):
            add('route.MDC'+letter+'.'+str(i),principal_diagnosis=code,sex='female' if letter in 'NO' else 'male')
    add('route.MDCA',principal_procedure=sets['OP_AA1'][0])
    for day in (10,28,29,365,366):
        add('route.MDCP.day'+str(day),age=0,age_days=day)
    add('route.MDCZ',principal_diagnosis='S25.401',secondary_diagnoses=['S24.100x011'])
    for name, diag, op, second in [('IC2','M16.900','81.5100','81.5400'),
                                  ('FL2',sets['DI_F00'][0],'37.9000x001','37.3401')]:
        for suffix, main, rest in [('single',op,[]),('duplicate',op,[op]),('distinct',op,[second]),
                                   ('secondary_only','00.0000',[op,second]),('reverse',second,[op])]:
            add('count.'+name+'.'+suffix,principal_diagnosis=diag,principal_procedure=main,secondary_procedures=rest)
    add('count.FL2.ablation_duplicate',principal_diagnosis=sets['DI_F00'][0],
        principal_procedure='37.3401',secondary_procedures=['37.3401'])
    add('count.FL2.ablation_distinct',principal_diagnosis=sets['DI_F00'][0],
        principal_procedure='37.3401',secondary_procedures=['37.3402'])
    audit = json.loads((directory/'set-audit.json').read_text())
    for entry in audit['items']:
        if entry['classification']=='exact_trauma_category':continue
        if entry['classification']=='fl2_combined_union_not_equivalent_predicate':
            candidate={'workbook_only':[], 'reference_only': sorted((set(sets['OP1_FL2']) | set(sets['OP2_FL2'])) - set(sets[entry['name']]))}
        else:
            candidate = entry.get('candidates', [entry])[0]
        if not candidate:continue
        for side in ('workbook_only','reference_only'):
            for code in candidate.get(side, []):
                if entry['name'].startswith('DI'):
                    add('set.'+entry['name']+'.'+code,principal_diagnosis=code,
                        age=0 if code.startswith('P') else 45,age_days=10 if code.startswith('P') else 16425,
                        sex='female' if code.startswith('O') else 'male')
                else:
                    letter=entry['name'].split('_')[-1][0]
                    diagnosis=sets.get('DI_'+letter+'00',['J18.900'])[0]
                    add('set.'+entry['name']+'.'+code,principal_diagnosis=diagnosis,principal_procedure=code)
    for code in ('S02.400','S02.400x001'):
        add('trauma.'+code,principal_diagnosis=code,secondary_diagnoses=['S24.100x011'])
    assert len({c['id'] for c in cases})==len(cases)
    return cases

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('directory',type=Path);args=p.parse_args()
    result=generate(args.directory)
    (args.directory/'all-mdc/cases.jsonl').write_text(''.join(json.dumps(c,ensure_ascii=False)+'\n' for c in result))
    print(json.dumps({'cases':len(result)}))
