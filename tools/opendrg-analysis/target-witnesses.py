"""Repair local witnesses intercepted by earlier ADRGs; bounded search, no reachability proof."""
import importlib.util
import itertools
import json
import sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('hierarchy_cases',Path(__file__).with_name('hierarchy-cases.py'))
h=importlib.util.module_from_spec(spec);spec.loader.exec_module(h)
from load_package import load_package
from drg_engine import group_drg


def generate(package, initial_cases, targets):
    loaded=load_package(package,['drg.cc_mcc'])
    rules=loaded['rules'];sets=json.loads((package/'sets.json').read_text());rules_by_target={r['action']['target']:r for r in rules if r['phase']=='adrg'}
    originals={c['intended_adrg']:c for c in initial_cases if c['id'].endswith('.none')}
    cases=[];gaps=[]
    for target in targets:
        rule=rules_by_target[target];base=originals[target]['case'];atoms=h.leaves(rule['when'])
        parent=next(r for r in rules if r['phase']=='mdc' and r['action']['target']==rule['parent'])
        before=[r for r in rules if r['phase']=='adrg' and r['parent']==rule['parent'] and r['priority']<rule['priority']]
        def values(field, ast):return sorted({code for e,neg in ast if not neg and e.get('field')==field and 'set' in e for code in sets[e['set']]})
        def dedup(items):return list(dict.fromkeys(items))
        diag=dedup([base['principal_diagnosis']]+values('principal_diagnosis',atoms)+values('principal_diagnosis',h.leaves(parent['when'])))
        ops=dedup([base['principal_procedure']]+values('principal_procedure',atoms))
        second=[base['secondary_diagnoses'],[]]+[[code] for code in values('secondary_diagnoses',atoms)]
        found=None; attempts=0
        for d,s,op in itertools.product(diag,second,ops):
            attempts+=1
            if attempts>100000:break
            case=dict(base,principal_diagnosis=d,secondary_diagnoses=s,principal_procedure=op)
            facts=h.adapt_case(case)
            if h.evaluate(parent['when'],facts,sets) is not True or h.evaluate(rule['when'],facts,sets) is not True:continue
            if any(h.evaluate(r['when'],facts,sets) is not False for r in before):continue
            decision=group_drg(rules,facts,sets,loaded['drg_plan'],loaded['dictionaries'],loaded['cc_mcc'])
            if decision['hierarchy'].get('adrg')==target:
                found=case;break
        if found is None:gaps.append({'target':target,'attempts':attempts,'status':'bounded_search_no_witness'})
        else:cases.append({'id':'repair.'+target,'case':found,'synthetic_only':True,'comparison':'complete','intended_adrg':target})
    return cases,gaps

if __name__=='__main__':
    package,source,out=map(Path,sys.argv[1:4]);out.mkdir(parents=True,exist_ok=True)
    cases,gaps=generate(package,[json.loads(l) for l in source.open()],['FQY','RM1','RM2','RQ1','WB2'])
    (out/'cases.jsonl').write_text(''.join(json.dumps(c,ensure_ascii=False)+'\n' for c in cases))
    (out/'gaps.json').write_text(json.dumps(gaps,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'cases':len(cases),'gaps':gaps}))
