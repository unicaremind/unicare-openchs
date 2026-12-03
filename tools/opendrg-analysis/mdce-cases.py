"""Deterministic synthetic MDCE probes drawn from source predicates, without expected group labels."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts'))
from drg_compiler import collect_sets
from rule_syntax import DRGParser, symbols
from cc_mcc import compile_cc_data


def generate(rows):
    sets = {name: item['codes'] for (_, name), item in collect_sets(rows).items()}
    scope = sets['DI_E00']
    cc = compile_cc_data(rows)
    exclusions = {k: {m['code'] for m in v} for k, v in cc['exclusions'].items()}
    def complication(principal, category, excluded=False):
        return next((code for code, entry in sorted(cc['entries'].items()) if entry['category'] == category and code != principal and
                     (principal in exclusions.get(entry['exclusion'], set())) == excluded), None)
    cases = []
    base = {'secondary_diagnoses': [], 'principal_procedure': None, 'secondary_procedures': [],
            'procedures_complete': True, 'sex': 'male', 'age': 45,
            'diagnosis_code_system': 'research-input', 'diagnosis_code_system_version': 'unverified',
            'procedure_code_system': 'research-input', 'procedure_code_system_version': 'unverified'}
    def add(identifier, patch, intended, comparison='complete', note=None):
        cases.append({'id': identifier, 'case': dict(base, **patch), 'intended_adrg': intended,
                      'comparison': comparison, 'note': note, 'synthetic_only': True})
    for row in rows:
        if row['kind'] != 'rule' or row['source']['sheet'] != 'ADRG' or row['raw'].get('D') != 'MDCE' or not row['raw'].get('C'):
            continue
        group = row['raw']['A']
        refs = symbols(DRGParser(row['raw']['C']).parse())
        diagnoses = sorted(set.intersection(scope, *(sets[n] for n in refs if n.startswith('DI_'))))
        if not diagnoses:
            raise ValueError('No source diagnosis witness for '+group)
        if not any(n.startswith('DI_') for n in refs):
            diagnoses = ['J18.900']
        operations = sorted(set.intersection(*(sets[n] for n in refs if n.startswith('OP_')))) if any(n.startswith('OP_') for n in refs) else [None]
        # Two edge members expose coding-list differences without claiming branch coverage.
        witnesses = list(dict.fromkeys([(diagnoses[0],operations[0]),(diagnoses[-1],operations[-1])]))
        for index, (diagnosis, operation) in enumerate(witnesses):
            mild, severe = complication(diagnosis, 'CC'), complication(diagnosis, 'MCC')
            if mild is None or severe is None:
                raise ValueError('Complication witness missing')
            for age in (6,7,45,69,70,90):
                for severity, secondary in [('none',[]),('cc',[mild]),('mcc',[severe]),('both',[mild,severe])]:
                    add(f'{group}.{index}.age{age}.{severity}', {'principal_diagnosis': diagnosis, 'principal_procedure': operation,
                        'secondary_diagnoses': secondary, 'age': age}, group)
            excluded = complication(diagnosis, 'MCC', True)
            if excluded:
                add(f'{group}.{index}.excluded-mcc', {'principal_diagnosis':diagnosis,'principal_procedure':operation,
                    'secondary_diagnoses':[excluded]}, group)
        if group == 'EB1':
            add('EB1.robot-secondary', {'principal_diagnosis':'J18.900','principal_procedure':operations[0],
                'secondary_procedures':[sorted(sets['OP_ARB'])[0]]}, group)
    add('ES4.secondary-valid-operation', {'principal_diagnosis':'J18.900','secondary_procedures':['81.5100']}, 'ES4',
        note='Valid secondary procedure alone must not be treated as a valid principal procedure')
    for field, value in [('age',None),('secondary_diagnoses',None),('procedures_complete',False),('age','')]:
        add('missing.'+field+'.'+str(value), {'principal_diagnosis':'J18.900',field:value}, 'ES4',
            comparison='unrepresentable_or_invalid',note='CSV cannot faithfully represent OpenCHS unknown/invalid input')
    for diagnoses in [[], ['A00.000x001'], ['A01.000x009']]:
        add('scope.newborn.'+str(len(cases)), {'principal_diagnosis':'J18.900','age':0,'age_days':10,'birth_weight':3000,
            'secondary_diagnoses':diagnoses}, 'ES4',comparison='scope_probe',note='Full reference can select earlier MDCP')
    if len({c['id'] for c in cases}) != len(cases):
        raise ValueError('Duplicate case IDs')
    return cases


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('audit_rows',type=Path); parser.add_argument('output',type=Path)
    args=parser.parse_args(); result=generate([json.loads(line) for line in args.audit_rows.open()])
    args.output.write_text(''.join(json.dumps(item,ensure_ascii=False,sort_keys=True)+'\n' for item in result))
    print(json.dumps({'cases':len(result),'intended_adrgs':len({item['intended_adrg'] for item in result})}))
