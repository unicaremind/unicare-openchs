"""Verify the complete synthetic release-boundary fixture without certifying production."""
import json
from pathlib import Path
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'docs/rule-analysis/synthetic-closure'


def load(name):
    return json.loads((FIXTURE / name).read_text())


def validate(schema_name, value):
    schema = json.loads((ROOT / 'schemas' / schema_name).read_text())
    errors = list(Draft202012Validator(schema).iter_errors(value))
    if errors:
        raise ValueError(f'{schema_name}: {errors[0].message}')


def main():
    profile = load('semantic-profile.json')
    validate('semantic-profile.schema.json', profile)
    for line in (FIXTURE / 'semantic-decisions.jsonl').read_text().splitlines():
        validate('semantic-decision.schema.json', json.loads(line))
    cases = []
    for line in (FIXTURE / 'validation-cases.jsonl').read_text().splitlines():
        case = json.loads(line)
        validate('validation-case.schema.json', case)
        cases.append(case)
    registry = load('registry.json')
    rehearsal = load('deployment-rehearsal.json')
    for step in rehearsal['steps']:
        if step['result'] != 'passed':
            raise ValueError(f"deployment step failed: {step['step']}")
    if registry['status'] != 'test_only' or registry['production_ready']:
        raise ValueError('synthetic registry must remain test_only and non-production')
    required = ['case-contract.json', 'observability-contract.json', 'performance-budget.json', 'change-governance.json']
    contracts = {name: load(name) for name in required}
    if any(value.get('production_ready') is not False for value in contracts.values()):
        raise ValueError('synthetic contracts must remain non-production')
    report = {
        'format_version': 'synthetic-closure-report-1',
        'status': 'passed',
        'production_ready': False,
        'semantic_decisions': 2,
        'validation_cases': len(cases),
        'deployment_steps': len(rehearsal['steps']),
        'contracts': required,
        'independent_golden_cases': 0,
        'limitations': ['All evidence is synthetic and cannot certify official business semantics or deployment.']
    }
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
