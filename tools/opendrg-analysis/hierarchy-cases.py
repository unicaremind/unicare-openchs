"""Find synthetic local predicate witnesses, then expose full-routing preemption separately."""
import itertools
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'scripts'))
from case_adapter import adapt_case
from runtime import evaluate


def leaves(expr, negated=False):
    if expr['op']=='not':
        return leaves(expr['arg'], not negated)
    if expr['op'] in ('all','any'):
        return [x for arg in expr['args'] for x in leaves(arg,negated)]
    return [(expr,negated)]


def generate(package, *, loaded=None):
    if loaded is None:
        from load_package import load_package
        loaded = load_package(package, ['drg.cc_mcc'])
    rules=loaded['rules']
    sets={name: sorted(members) for name, members in loaded['sets'].items()}
    mdc={r['action']['target']:r for r in rules if r['phase']=='mdc'}
    cc=loaded['cc_mcc'].data if loaded['cc_mcc'] is not None else {'entries': {}, 'exclusions': {}}
    exclusions={k:{v['code'] for v in vals} for k,vals in cc['exclusions'].items()}
    cases,missing=[],[]
    def edges(values):
        values=sorted(set(values)); return values[:3]+values[-3:] if len(values)>6 else values
    for rule in rules:
        if rule['phase']!='adrg':continue
        parent=mdc[rule['parent']]
        atoms=leaves(rule['when'])
        matoms=leaves(parent['when'])
        def codes(field, atoms):
            return [code for e,neg in atoms if not neg and e.get('field')==field and 'set' in e for code in sets[e['set']]]
        md=set(codes('principal_diagnosis',matoms))
        rd=set(codes('principal_diagnosis',atoms))
        diagnoses=edges((md & rd) or rd or md or {'J18.900'})
        ops=[None]+edges(codes('principal_procedure',atoms)+codes('all_procedures',atoms))
        second_di=list(dict.fromkeys(sets[e['set']][0] for e,neg in atoms+matoms if not neg and e.get('field') in ('secondary_diagnoses','all_diagnoses') and 'set' in e))
        second_op=list(dict.fromkeys(sets[e['set']][0] for e,neg in atoms if not neg and e.get('field') in ('secondary_procedures','all_procedures') and 'set' in e))
        for e,neg in atoms:
            if not neg and e['op']=='count_intersection':second_op.extend(sets[e['set']][:e['value']])
        ages=[0] if rule['parent']=='MDCP' else [45,70,6,0,18,17]
        weights=[3000,500,999,1000,1499,1500,1999,2000,2499,2500] if rule['parent']=='MDCP' else [3000]
        found=None
        for diagnosis,op,age,weight,sex in itertools.product(diagnoses,ops,ages,weights,['female','male'] if rule['parent'] in ('MDCN','MDCO') else ['male','female']):
            case={'age':age,'age_days':(29 if rule['action']['target']=='PV1' else 10) if age==0 else age*365,'birth_weight':weight,'sex':sex,
                'principal_diagnosis':diagnosis,'secondary_diagnoses':second_di,
                'principal_procedure':op,'secondary_procedures':list(dict.fromkeys(second_op)), 'procedures_complete':True,
                'diagnosis_code_system':'research-input','diagnosis_code_system_version':'unverified',
                'procedure_code_system':'research-input','procedure_code_system_version':'unverified'}
            facts=adapt_case(case)
            if evaluate(parent['when'],facts,sets) is True and evaluate(rule['when'],facts,sets) is True:
                found=case;break
        if found is None:
            missing.append({'id':rule['id'],'target':rule['action']['target'],'reason':'heuristic did not find witness; not proof of unreachability'})
            continue
        for category in ('none','CC','MCC'):
            case=dict(found)
            if category!='none':
                code=next((code for code,e in sorted(cc['entries'].items()) if e['category']==category and code!=case['principal_diagnosis'] and case['principal_diagnosis'] not in exclusions.get(e['exclusion'],set())),None)
                if code is None:continue
                case['secondary_diagnoses']=list(dict.fromkeys(second_di+[code]))
            cases.append({'id':'hierarchy.'+rule['action']['target']+'.'+category,'case':case,'comparison':'complete',
                'intended_adrg':rule['action']['target'],'synthetic_only':True})
    return cases,missing

if __name__=='__main__':
    package=Path(sys.argv[1]); output=Path(sys.argv[2]);output.mkdir(parents=True,exist_ok=True)
    cases,missing=generate(package)
    (output/'cases.jsonl').write_text(''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in cases))
    (output/'witness-gaps.json').write_text(json.dumps(missing,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'cases':len(cases),'local_adrg_witnesses':len({c['intended_adrg'] for c in cases}),'no_witness':len(missing)}))
