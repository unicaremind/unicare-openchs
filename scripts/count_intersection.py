"""Explicit source count lowering and conservative interval evaluation."""
import re
from rule_syntax import SyntaxFailure


def validate_count_policy(policy):
    if not isinstance(policy, dict) or set(policy) != {'source_sha256', 'status', 'count_mode'}:
        raise ValueError('invalid count policy envelope')
    if not isinstance(policy['source_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', policy['source_sha256']):
        raise ValueError('invalid count source hash')
    if policy['status'] != 'draft' or policy['count_mode'] not in ('unique_codes', 'occurrences'):
        raise ValueError('unsupported count policy')


def lower_count(node, policy, source_hash, index, used):
    if policy is None:
        raise SyntaxFailure('count requires explicit policy')
    left, right, op = node['left'], node['right'], node['op']
    if right['op'] == 'length':
        left, right = right, left
        op = {'<': '>', '<=': '>=', '>': '<', '>=': '<=', '=': '=', '==': '==', '!=': '!='}[op]
    if left['op'] != 'length' or right['op'] != 'number' or type(right['value']) is not int or right['value'] < 0:
        raise SyntaxFailure('count comparison requires a nonnegative integer')
    intersection = left['arg']
    if intersection['op'] != 'intersection' or len(intersection['args']) != 2:
        raise SyntaxFailure('only a named set intersected with all procedures is supported')
    named, fields = intersection['args']
    if fields['op'] == 'symbol':
        named, fields = fields, named
    if named['op'] != 'symbol' or fields['op'] != 'collection':
        raise SyntaxFailure('unsupported count operands')
    if len(fields['args']) != 2 or any(n['op'] != 'symbol' for n in fields['args']) or {n['name'] for n in fields['args']} != {'ZYSS', 'QTSS'}:
        raise SyntaxFailure('count scope must be principal and secondary procedures')
    name = named['name']
    entry = index.get((source_hash, name))
    if entry is None or entry['type'] != 'OP':
        raise SyntaxFailure('count needs a source-bound operation set')
    used[name] = entry
    predicate = {'op': 'count_intersection', 'field': 'all_procedures', 'set': name,
                 'count_mode': policy['count_mode'], 'value': right['value'],
                 'comparison': {'=': 'eq', '==': 'eq', '!=': 'eq', '<': 'lt', '<=': 'lte', '>': 'gt', '>=': 'gte'}[op]}
    return {'op': 'not', 'arg': predicate} if op == '!=' else predicate


def evaluate_count(expr, case, sets):
    if expr.get('count_mode') not in ('unique_codes', 'occurrences'):
        raise ValueError('invalid count mode')
    if expr.get('comparison') not in ('eq', 'lt', 'lte', 'gt', 'gte') or type(expr.get('value')) is not int or expr['value'] < 0:
        raise ValueError('invalid count comparison')
    if expr['set'] not in sets:
        raise ValueError('missing count set: ' + expr['set'])
    members = set(sets[expr['set']])
    field = expr['field']
    if field not in ('secondary_procedures', 'all_procedures', 'secondary_diagnoses', 'all_diagnoses'):
        raise ValueError('count requires a list field')
    items = case.get(field)
    if items is not None and (not isinstance(items, list) or any(not isinstance(x, str) for x in items)):
        raise ValueError('count requires a code list')
    complete = items is not None and case.get(field + '_complete') is True
    matched = [x for x in (items or []) if x in members]
    lower = len(set(matched)) if expr['count_mode'] == 'unique_codes' else len(matched)
    upper = lower if complete else len(members) if expr['count_mode'] == 'unique_codes' else float('inf')
    if not members:
        upper = 0
    target, op = expr['value'], expr['comparison']
    if op == 'eq':
        return True if lower == upper == target else False if target < lower or target > upper else 'unknown'
    true, false = {
        'lt': (upper < target, lower >= target),
        'lte': (upper <= target, lower > target),
        'gt': (lower > target, upper <= target),
        'gte': (lower >= target, upper < target),
    }[op]
    return True if true else False if false else 'unknown'
