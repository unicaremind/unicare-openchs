"""Explicit draft interpretation of DRG list membership and set collections."""
import re
from rule_syntax import SyntaxFailure

FIELDS = {'ZYZD': ('principal_diagnosis', 'DI', False),
          'QTZD': ('secondary_diagnoses', 'DI', True),
          'ZYSS': ('principal_procedure', 'OP', False),
          'QTSS': ('secondary_procedures', 'OP', True)}


def validate_list_policy(policy):
    if not isinstance(policy, dict) or set(policy) != {'source_sha256', 'status', 'list_quantifier', 'field_collection', 'set_collection'}:
        raise ValueError('invalid list policy envelope')
    if not isinstance(policy['source_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', policy['source_sha256']):
        raise ValueError('invalid list policy source hash')
    if (policy['status'], policy['list_quantifier'], policy['field_collection'], policy['set_collection']) != ('draft', 'any', 'union', 'union'):
        raise ValueError('only explicit draft any/union/union policy is supported')


def symbols(node):
    if node['op'] == 'symbol':
        return [node['name']]
    if node['op'] == 'collection' and node['args']:
        return [name for child in node['args'] for name in symbols(child)]
    raise SyntaxFailure('unsupported membership operand')


def lower_membership(left, right, source_hash, index, used, policy):
    names = symbols(left)
    if any(name not in FIELDS for name in names):
        raise SyntaxFailure('unsupported case field collection')
    kinds = {FIELDS[name][1] for name in names}
    if len(kinds) != 1:
        raise SyntaxFailure('mixed diagnosis and operation collection')
    kind = next(iter(kinds))
    needs_policy = left['op'] == 'collection' or right['op'] == 'collection' or any(FIELDS[n][2] for n in names)
    if needs_policy and policy is None:
        raise SyntaxFailure('list membership needs explicit policy')
    set_names = list(dict.fromkeys(symbols(right)))
    for name in set_names:
        entry = index.get((source_hash, name))
        if entry is None or name in ('CC', 'MCC'):
            raise SyntaxFailure('missing source-bound ordinary set: ' + name)
        if entry['type'] != kind:
            raise SyntaxFailure('set operand type mismatch: ' + name)
        used[name] = entry
    field_names = set(names)
    if field_names == {'ZYZD', 'QTZD'}:
        field, many = 'all_diagnoses', True
    elif field_names == {'ZYSS', 'QTSS'}:
        field, many = 'all_procedures', True
    elif len(field_names) == 1:
        field, _, many = FIELDS[names[0]]
    else:
        raise SyntaxFailure('unsupported case collection')
    args = [{'op': 'any_in_set' if many else 'in_set', 'field': field, 'set': name} for name in set_names]
    return (args[0] if len(args) == 1 else {'op': 'any', 'args': args}), needs_policy
