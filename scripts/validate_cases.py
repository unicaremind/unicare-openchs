"""Compare independently supplied expectations without issuing release approval."""
import json
import hashlib
from pathlib import Path

from jsonschema import Draft202012Validator

from batch_io import read_records
from batch_runner import prepare_package
from load_package import CaseInputError, _group_loaded
from artifact_hash import canonical_json
from execution_identity import execution_identity

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / 'schemas/validation-case.schema.json').read_text())
VALIDATOR = Draft202012Validator(SCHEMA)


def validate_cases(package, cases, *, mode='production', context=None, registered_fact_providers=()):
    loaded = prepare_package(package, registered_fact_providers, mode, context)
    counts = {'total': 0, 'pending': 0, 'invalid': 0, 'reviewed': 0, 'synthetic': 0,
              'reviewed_passed': 0, 'reviewed_failed': 0, 'synthetic_passed': 0, 'synthetic_failed': 0}
    records = []
    identity, digest = execution_identity(), hashlib.sha256()
    seen = set()
    for line, record, error in read_records(cases, digest=digest):
        counts['total'] += 1
        if error is None and next(VALIDATOR.iter_errors(record), None) is not None:
            error = 'VALIDATION_RECORD_INVALID'
        if error:
            counts['invalid'] += 1
            records.append({'line': line, 'error_code': error})
            continue
        category = record['review_status']
        if category == 'pending':
            counts['pending'] += 1
            records.append({'line': line, 'classification': 'pending'})
            continue
        if (record['artifact_hash'] != loaded['artifact_hash'] or
                record['code_dictionary_systems'] != loaded['manifest']['code_dictionary_systems'] or
                record['code_dictionary_versions'] != loaded['manifest']['code_dictionary_versions'] or
                record['expected']['system'] != loaded['manifest']['system']):
            counts['invalid'] += 1
            records.append({'line': line, 'error_code': 'EVIDENCE_PACKAGE_BINDING_MISMATCH'})
            continue
        case_key = (category, hashlib.sha256(canonical_json(record['case'])).hexdigest())
        if case_key in seen:
            counts['invalid'] += 1
            records.append({'line': line, 'error_code': 'DUPLICATE_VALIDATION_CASE'})
            continue
        seen.add(case_key)
        try:
            result = _group_loaded(loaded, record['case'], mode=mode, context=context, trace_limit=0)
        except CaseInputError:
            counts['invalid'] += 1
            records.append({'line': line, 'error_code': 'CASE_INVALID'})
            continue
        actual = {key: result[key] for key in ('system', 'status', 'group')}
        actual.update({key: result['details'][key] for key in ('candidates', 'missing_paths')})
        actual['reason_codes'] = result['reason_codes']
        # These three fields are sets of conclusions, not ordered decision paths.
        changed = [key for key, expected in record['expected'].items()
                   if (sorted(actual[key]) != sorted(expected) if isinstance(expected, list)
                       else actual[key] != expected)]
        counts[category] += 1
        counts[category + ('_failed' if changed else '_passed')] += 1
        records.append({'line': line, 'classification': category,
                        'passed': not changed, 'mismatched_fields': sorted(changed)})
    return {'complete': True, 'artifact_hash': loaded['artifact_hash'], 'execution_mode': mode,
            'cases_sha256': digest.hexdigest(), 'execution_identity': identity,
            'counts': counts, 'records': records,
            'reviewed_pass_rate': counts['reviewed_passed'] / counts['reviewed'] if counts['reviewed'] else None,
            'release_authorized': False, 'evidence_authenticity_verified': False}
