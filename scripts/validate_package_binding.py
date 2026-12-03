"""Validate package/profile identity and rule references before runtime loading."""
from validate_profile import validate as validate_profile

def validate_binding(package, profile, rules, registered_fact_providers):
    errors = list(validate_profile(profile))
    if errors:
        return errors
    if package.get('system') != profile.get('system'):
        errors.append('package.system and profile.system differ')
    if package.get('rule_version') != profile.get('version'):
        errors.append('package.rule_version and profile.version differ')
    declared = set(profile.get('fact_providers', []))
    missing = declared - set(registered_fact_providers)
    errors.extend(f'unregistered fact provider: {x}' for x in sorted(missing))
    # Binding precedes engine validation; never dereference unvalidated JSON rows.
    if not isinstance(rules, list):
        errors.append('rules must be a list')
        return errors
    rule_ids = set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or not isinstance(rule.get('id'), str) or not rule['id']:
            errors.append(f'invalid rule identity at index {index}')
        else:
            rule_ids.add(rule['id'])
    if errors:
        return errors
    for edge in profile.get('coverage_edges', []):
        for key in ('from', 'to'):
            value = edge.get(key, '')
            if value.startswith('rule:') and value[5:] not in rule_ids:
                errors.append(f'coverage edge {key} rule missing: {value[5:]}')
    return errors
