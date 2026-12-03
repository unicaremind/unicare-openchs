"""Explicit, source-bound demographic lowering configuration; no default mapping."""
import copy
import hashlib
import json

NUMERIC = {'NL': ('age', 'completed_years'), 'XSRTL': ('age_days', 'days'),
           'XSRTZ': ('birth_weight', 'grams')}


def validate_mapping(mapping):
    if not isinstance(mapping, dict) or set(mapping) != {'source_sha256', 'status', 'bindings'}:
        raise ValueError('invalid demographic mapping envelope')
    digest = mapping['source_sha256']
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('invalid demographic source hash')
    if mapping['status'] != 'draft':
        raise ValueError('demographic mappings currently support draft review only')
    if not isinstance(mapping['bindings'], dict) or not mapping['bindings']:
        raise ValueError('demographic bindings must be a nonempty object')
    for symbol, binding in mapping['bindings'].items():
        if symbol not in (*NUMERIC, 'XB') or not isinstance(binding, dict):
            raise ValueError('unsupported demographic symbol')
        required = {'field', 'unit', 'reference_point'} if symbol in NUMERIC else {'field', 'values'}
        if set(binding) != required:
            raise ValueError('invalid demographic binding fields: ' + symbol)
        if symbol in NUMERIC:
            if (binding['field'], binding['unit']) != NUMERIC[symbol]:
                raise ValueError('unsupported demographic field or unit: ' + symbol)
            if binding['reference_point'] not in ('admission', 'discharge', 'birth'):
                raise ValueError('invalid demographic reference point')
            if symbol == 'XSRTZ' and binding['reference_point'] != 'birth':
                raise ValueError('birth weight must refer to birth')
        else:
            values = binding['values']
            if binding['field'] != 'sex' or not isinstance(values, dict) or not values:
                raise ValueError('invalid sex mapping')
            if any(not isinstance(k, str) or not k.isascii() or not k.isdigit() or
                   (len(k) > 1 and k.startswith('0')) or v not in ('male', 'female', 'other')
                   for k, v in values.items()):
                raise ValueError('invalid source sex code or target')


def validate_package_mapping(manifest, rules, mapping):
    """Bind DRG demographic fields to a source-scoped explicit mapping."""
    fields = {field for field, unit in NUMERIC.values()} | {'sex'}
    referenced = []
    for rule in rules:
        pending = [rule.get('when', {})]
        used = set()
        while pending:
            expression = pending.pop()
            if not isinstance(expression, dict):
                continue  # Rule validation remains the executor's responsibility.
            field = expression.get('field')
            if isinstance(field, str) and field in fields:
                used.add(field)
            args = expression.get('args', [])
            if isinstance(args, list):
                pending.extend(args)
            if 'arg' in expression:
                pending.append(expression['arg'])
        if used:
            referenced.append((rule, used))
    if manifest['system'] != 'DRG':
        if mapping is not None:
            raise ValueError('DRG demographic mapping cannot be used in a DIP package')
        return
    if mapping is None:
        if referenced:
            raise ValueError('DRG demographic rules require demographic-mapping.json')
        return
    validate_mapping(mapping)
    if mapping['source_sha256'] not in manifest['source_sha256']:
        raise ValueError('demographic mapping source is not bound to manifest')
    bound_fields = {binding['field'] for binding in mapping['bindings'].values()}
    for rule, used in referenced:
        if not used <= bound_fields:
            raise ValueError('missing demographic field binding: ' + ', '.join(sorted(used - bound_fields)))
        if rule.get('source', {}).get('sha256') != mapping['source_sha256']:
            raise ValueError('demographic rule source differs from mapping')


def mapping_digest(mapping):
    return hashlib.sha256(json.dumps(mapping, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def lower_comparison(node, mapping, used):
    left, right, op = node['left'], node['right'], node['op']
    if left['op'] == 'number' and right['op'] == 'symbol':
        left, right = right, left
        op = {'<': '>', '<=': '>=', '>': '<', '>=': '<=', '=': '=', '==': '==', '!=': '!='}[op]
    if left['op'] != 'symbol' or right['op'] != 'number':
        raise ValueError('demographic comparisons require a symbol and numeric constant')
    symbol = left['name']
    if mapping is None or symbol not in mapping['bindings']:
        raise ValueError('missing demographic binding: ' + symbol)
    binding = mapping['bindings'][symbol]
    value = right['value']
    if symbol == 'XB':
        if op not in ('=', '==', '!=') or str(value) not in binding['values']:
            raise ValueError('unmapped or ordered sex comparison')
        value = binding['values'][str(value)]
    used[symbol] = copy.deepcopy(binding)
    predicate = {'op': {'=': 'eq', '==': 'eq', '!=': 'eq', '<': 'lt', '<=': 'lte', '>': 'gt', '>=': 'gte'}[op],
                 'field': binding['field'], 'value': value}
    return {'op': 'not', 'arg': predicate} if op == '!=' else predicate
