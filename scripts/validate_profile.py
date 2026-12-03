"""Validate SemanticProfile beyond JSON Schema."""
import json, sys
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from jsonschema import Draft202012Validator
ROOT = Path(__file__).resolve().parents[1]
MAX_DIP_PHASES = 10_000
MAX_DIP_COVERAGE_EDGES = 10_000

def validate(profile):
    # Bound DIP declarations before Schema or graph traversal. Malformed types
    # still go through Schema validation below.
    if isinstance(profile, dict) and profile.get('system') == 'DIP':
        for field, limit in (('phases', MAX_DIP_PHASES), ('coverage_edges', MAX_DIP_COVERAGE_EDGES)):
            value = profile.get(field)
            if isinstance(value, list) and len(value) > limit:
                return [f'DIP graph resource limit exceeded: {field} ({len(value)} > {limit})']
    schema=json.loads((ROOT/'schemas/semantic-profile.schema.json').read_text())
    errors=[e.message for e in Draft202012Validator(schema).iter_errors(profile)]
    if errors:
        return errors
    phases=set(profile.get('phases',[])); graph={}
    for e in profile.get('coverage_edges',[]):
        for key in ('from','to'):
            if e.get(key) not in phases and not str(e.get(key,'')).startswith(('rule:','phase:')): errors.append(f"coverage edge {key} undeclared: {e.get(key)}")
        graph.setdefault(e.get('from'),set()).add(e.get('to'))
    try:
        TopologicalSorter(graph).prepare()
    except CycleError:
        errors.append('coverage_edges must form a DAG')
    if profile.get('system')=='DRG' and 'drg.cc_mcc' not in profile.get('fact_providers',[]): errors.append('DRG profile must declare drg.cc_mcc fact provider')
    return errors
if __name__=='__main__':
    es=validate(json.loads(Path(sys.argv[1]).read_text())); [print('ERROR:',e) for e in es]; raise SystemExit(2 if es else 0)
