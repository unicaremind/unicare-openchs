"""Semantic package diff and case replay, without treating agreement as truth."""
import hashlib
from batch_io import read_records
from batch_runner import prepare_package
from load_package import CaseInputError, _group_loaded
from execution_identity import execution_identity


def _mapping_diff(before, after):
    return {'added': sorted(after.keys() - before.keys()),
            'removed': sorted(before.keys() - after.keys()),
            'changed': sorted(key for key in before.keys() & after.keys() if before[key] != after[key])}


def _dictionary_diff(before, after):
    """Return namespace and closure-member changes without exposing case data."""
    namespaces = _mapping_diff(before, after)
    details = {}
    for name in sorted(before.keys() & after.keys()):
        old, new = before[name], after[name]
        old_closures = old.get('closures', {})
        new_closures = new.get('closures', {})
        details[name] = {
            'code_system_changed': old.get('code_system') != new.get('code_system'),
            'version_changed': old.get('version') != new.get('version'),
            'closures': _mapping_diff(old_closures, new_closures),
            'member_changes': {
                code: {
                    'added': sorted(set(new_closures[code]) - set(old_closures[code])),
                    'removed': sorted(set(old_closures[code]) - set(new_closures[code])),
                }
                for code in sorted(old_closures.keys() & new_closures.keys())
                if old_closures[code] != new_closures[code]
            },
        }
    return namespaces, details


def diff_loaded(before, after):
    old_rules = {rule['id']: rule for rule in before['rules']}
    new_rules = {rule['id']: rule for rule in after['rules']}
    dictionaries, dictionary_details = _dictionary_diff(before['dictionaries'], after['dictionaries'])
    return {'before_hash': before['artifact_hash'], 'after_hash': after['artifact_hash'],
            'rules': _mapping_diff(old_rules, new_rules),
            'rule_order_changed': [r['id'] for r in before['rules']] != [r['id'] for r in after['rules']],
            'sets': _mapping_diff(before['sets'], after['sets']),
            'dictionaries': dictionaries,
            'dictionary_details': dictionary_details,
            'files': _mapping_diff(before['file_digests'], after['file_digests']),
            'manifest_fields': [key for key in _changed_fields(before['manifest'], after['manifest'])
                                if key != 'artifact_hash'],
            'profile_fields': _changed_fields(before['profile'], after['profile']),
            'drg_plan_changed': before['drg_plan'] != after['drg_plan']}


def _changed_fields(before, after):
    return sorted(key for key in before.keys() | after.keys()
                  if key not in before or key not in after or before[key] != after[key])


def result_projection(result):
    """Compare all decision details; only output trace and release identity are omitted."""
    details = {key: value for key, value in result['details'].items()
               if key not in ('trace_summary', 'execution_mode', 'production_ready')}
    return {key: result[key] for key in ('system', 'status', 'group', 'reason_codes')} | {'details': details}


def compare_packages(before_path, after_path, cases=None, *, mode='production', context=None,
                     registered_fact_providers=()):
    providers = tuple(registered_fact_providers)
    before = prepare_package(before_path, providers, mode, context)
    after = prepare_package(after_path, providers, mode, context)
    if before['manifest']['system'] != after['manifest']['system']:
        raise ValueError('package comparison requires the same system')
    diff = diff_loaded(before, after)
    identity = execution_identity()
    if cases is None:
        return {'complete': True, 'package_diff': diff, 'replay': None, 'execution_identity': identity,
                'independent_validation': False}
    records = []
    counts = {'total': 0, 'unchanged': 0, 'changed': 0, 'invalid': 0}
    digest = hashlib.sha256()
    for line, case, error in read_records(cases, digest=digest):
        counts['total'] += 1
        if error:
            records.append({'line': line, 'error_code': error})
            counts['invalid'] += 1
            continue
        outputs = []
        for loaded in (before, after):
            try:
                outputs.append(result_projection(_group_loaded(loaded, case, mode=mode, context=context, trace_limit=0)))
            except CaseInputError:
                outputs.append({'error_code': 'CASE_INVALID'})
        if any('error_code' in value for value in outputs):
            counts['invalid'] += 1
            records.append({'line': line, 'before_error': outputs[0].get('error_code'),
                            'after_error': outputs[1].get('error_code'), 'classification': 'invalid'})
        elif outputs[0] != outputs[1]:
            counts['changed'] += 1
            # Report changed fields only: no case content or CC/MCC case-derived data.
            records.append({'line': line, 'classification': 'changed',
                            'changed_fields': _changed_fields(outputs[0], outputs[1])})
        else:
            counts['unchanged'] += 1
    return {'complete': True, 'package_diff': diff, 'replay': counts | {'records': records},
            'cases_sha256': digest.hexdigest(), 'execution_identity': identity,
            'independent_validation': False}
