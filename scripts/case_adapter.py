"""Validate external MedicalCase and derive private, per-call procedure views."""
import copy
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from request_io import check_case_limits

SCHEMA = json.loads((Path(__file__).resolve().parents[1] /
                     'schemas/medical-case.schema.json').read_text(encoding='utf-8'))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


def adapt_case(case):
    check_case_limits(case)
    error = next(VALIDATOR.iter_errors(case), None)
    if error is not None:
        raise ValueError('invalid MedicalCase: ' + error.message)
    facts = copy.deepcopy(case)
    complete = case.get('procedures_complete', False)
    principal = case.get('principal_procedure')
    secondary = case.get('secondary_procedures')
    items, paths = [], []
    if principal is not None:
        items.append(principal)
        paths.append('/case/principal_procedure')
    for index, code in enumerate(secondary or []):
        items.append(code)
        paths.append(f'/case/secondary_procedures/{index}')
    missing = []
    if principal is None and not complete:
        missing.append('/case/principal_procedure')
    if secondary is None:
        missing.append('/case/secondary_procedures')
    if not complete:
        missing.append('/case/procedures_complete')
    facts.update({
        'procedures_complete': complete,
        'all_procedures': items,
        'all_procedures_complete': complete,
        'secondary_procedures_complete': complete,
        '_view_sources': {'all_procedures': paths},
        '_missing_paths': {'all_procedures': missing,
                           'secondary_procedures': [p for p in missing if p != '/case/principal_procedure']},
    })
    diagnoses = case.get('secondary_diagnoses')
    diagnoses_complete = case.get('diagnoses_complete', diagnoses is not None)
    diagnosis_missing = [] if diagnoses is not None else ['/case/secondary_diagnoses']
    if case.get('diagnoses_complete') is False:
        diagnosis_missing.append('/case/diagnoses_complete')
    facts['all_diagnoses'] = [case['principal_diagnosis']] + list(diagnoses or [])
    facts['all_diagnoses_complete'] = diagnoses_complete
    facts['secondary_diagnoses_complete'] = diagnoses_complete
    facts['_view_sources']['all_diagnoses'] = ['/case/principal_diagnosis'] + [
        f'/case/secondary_diagnoses/{i}' for i in range(len(diagnoses or []))]
    facts['_missing_paths']['all_diagnoses'] = list(diagnosis_missing)
    facts['_missing_paths']['secondary_diagnoses'] = list(diagnosis_missing)
    return facts
