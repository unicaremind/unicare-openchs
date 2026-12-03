"""Bounded source-to-IR lowering; output is a candidate, not a certified group."""
from rule_syntax import dip_expression, SyntaxFailure
import re


def compile_neonatal(row):
    """Lower source age/weight bands with an unresolved diagnosis dictionary binding."""
    raw, source = row['raw'], row['source']
    age = re.fullmatch(r'<(\d+)天', raw.get('F', '').strip())
    weight = re.fullmatch(r'出生体重(\d+)-(\d+)克', raw.get('G', '').strip())
    if (raw.get('D') != 'P07' or not age or not weight or
            raw.get('H', '').strip() != '诊断中包含P07，不限定为主要诊断'):
        return None
    lower, upper = map(int, weight.groups())
    if lower > upper:
        return None
    n = source['row']
    predicates = [
        {'op': 'code_descendant_of', 'field': 'all_diagnoses', 'code': 'P07', 'dictionary': 'diagnosis'},
        {'op': 'lt', 'field': 'age_days', 'value': int(age[1])},
        {'op': 'gte', 'field': 'birth_weight', 'value': lower},
        {'op': 'lte', 'field': 'birth_weight', 'value': upper},
    ]
    ir = {'dsl_version': '0.1.0', 'id': row['id'], 'system': 'DIP', 'phase': 'early',
          'priority': int(raw['B']), 'parent': None, 'when': {'op': 'all', 'args': predicates},
          'action': {'type': 'candidate', 'target': 'source-candidate:' + row['id']},
          'source': {k: source[k] for k in ('sha256', 'workbook', 'sheet')}}
    ir['source']['cells'] = [f'{c}{n}' for c in ('B', 'D', 'F', 'G', 'H')]
    return {'ir': ir, 'sets': {}, 'production_ready': False,
            'interpretation': {'diagnosis': 'dictionary_descendant', 'scope': 'all_diagnoses',
                               'age_days_upper_exclusive': int(age[1]), 'birth_weight_closed_interval': [lower, upper]},
            'source_map': {'/when/args/0': [f'D{n}', f'H{n}'], '/when/args/1': [f'F{n}'],
                           '/when/args/2': [f'G{n}'], '/when/args/3': [f'G{n}']},
            'remaining_requirements': ['code_dictionary_binding', 'candidate_priority_review', 'independent_grouping_cases']}


def compile_early(row):
    source = row['source']
    raw = row['raw']
    if row['system'] != 'DIP' or source['sheet'] != '一、先期分组' or row['kind'] != 'rule':
        return None
    if raw.get('D', '').strip() != '所有诊断':
        return compile_neonatal(row)
    try:
        expression = dip_expression(raw.get('F', ''), 'OP')
    except SyntaxFailure:
        return None
    conjunction = expression['op'] == 'conjunction'
    nodes = expression.get('args', []) if expression['op'] in ('alternatives', 'conjunction') else [expression]
    if not nodes or any(n['op'] != 'code' or n['kind'] != 'OP' for n in nodes):
        return None
    codes = list(dict.fromkeys(n['value'] for n in nodes))
    note = raw.get('H', '').strip()
    expected_note = ('手术操作中须同时包含' + '和'.join(codes) if conjunction
                     else '手术操作中包含' + '或'.join(codes)) + '，不限定为主要手术操作'
    if conjunction and not note:
        return None  # '+' alone does not establish the procedure scope.
    if note and note != expected_note:
        return None  # An unrecognized note must never be silently discarded.
    field = 'all_procedures' if note else 'principal_procedure'
    set_id = row['id'] + ':operations'
    predicate = ({'op': 'all_codes_present', 'field': field, 'codes': codes} if conjunction
                 else {'op': 'any_in_set' if note else 'in_set', 'field': field, 'set': set_id})
    number = source['row']
    cells = [f'{c}{number}' for c in ('B', 'D', 'F')] + ([f'H{number}'] if note else [])
    ir = {
        'dsl_version': '0.1.0', 'id': row['id'], 'system': 'DIP', 'phase': 'early',
        'priority': int(raw['B']), 'parent': None,
        'when': {'op': 'all', 'args': [{'op': 'literal', 'value': True}, predicate]},
        'action': {'type': 'candidate', 'target': 'source-candidate:' + row['id']},
        'source': {k: source[k] for k in ('sha256', 'workbook', 'sheet')},
    }
    ir['source']['cells'] = cells
    return {
        'ir': ir, 'sets': {set_id: codes}, 'production_ready': False,
        'interpretation': {'diagnosis': 'unrestricted', 'procedure': 'all_codes_required' if conjunction else 'exact_alternatives', 'scope': field},
        'source_map': {'/when/args/0': [f'D{number}'], '/when/args/1': [f'F{number}'] + ([f'H{number}'] if note else [])},
        'remaining_requirements': ['code_dictionary_binding', 'candidate_priority_review', 'independent_grouping_cases'],
    }
