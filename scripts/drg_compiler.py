"""Lower scalar DRG membership expressions with source-bound typed sets."""
from rule_syntax import DRGParser, SyntaxFailure
from demographic_mapping import validate_mapping, lower_comparison, mapping_digest
from list_membership import validate_list_policy, lower_membership
from count_intersection import validate_count_policy, lower_count
from list_membership import symbols as membership_symbols

SCALARS = {'ZYZD': ('principal_diagnosis', 'DI'), 'ZYSS': ('principal_procedure', 'OP')}


def collect_sets(rows):
    index = {}
    for row in rows:
        source, raw = row['source'], row['raw']
        if row['system'] != 'DRG' or source['sheet'] != '集合' or row['kind'] != 'set_member':
            continue
        key = (source['sha256'], raw['A'])
        entry = index.setdefault(key, {'type': raw['D'], 'codes': set(), 'rows': [],
                                      'sha256': source['sha256'], 'workbook': source['workbook']})
        if entry['type'] != raw['D'] or raw['D'] not in ('DI', 'OP'):
            raise ValueError('conflicting DRG set type: ' + raw['A'])
        entry['codes'].add(raw['B'])
        entry['rows'].append(source['row'])
    return index


def compile_drg(row, index, demographic_mapping=None, list_policy=None, count_policy=None):
    source, raw = row['source'], row['raw']
    if row['system'] != 'DRG' or row['kind'] != 'rule' or source['sheet'] not in ('MDC', 'ADRG', 'DRG'):
        return None
    text = raw.get('C', '').strip()
    if not text:
        return None
    if demographic_mapping is not None:
        validate_mapping(demographic_mapping)
        if demographic_mapping['source_sha256'] != source['sha256']:
            raise ValueError('demographic mapping source hash mismatch')
    if list_policy is not None:
        validate_list_policy(list_policy)
        if list_policy['source_sha256'] != source['sha256']:
            raise ValueError('list policy source hash mismatch')
    used, required_facts, used_bindings = {}, set(), {}
    if count_policy is not None:
        validate_count_policy(count_policy)
        if count_policy['source_sha256'] != source['sha256']:
            raise ValueError('count policy source hash mismatch')
    list_policy_used = count_policy_used = False
    def lower(node):
        nonlocal list_policy_used, count_policy_used
        op = node['op']
        if op in ('and', 'or'):
            return {'op': 'all' if op == 'and' else 'any', 'args': [lower(arg) for arg in node['args']]}
        if op == 'not':
            return {'op': 'not', 'arg': lower(node['arg'])}
        if op in ('=', '==', '!=', '<', '<=', '>', '>='):
            if node['left']['op'] == 'length' or node['right']['op'] == 'length':
                predicate = lower_count(node, count_policy, source['sha256'], index, used)
                count_policy_used = True
                return predicate
            try:
                return lower_comparison(node, demographic_mapping, used_bindings)
            except ValueError as error:
                raise SyntaxFailure(str(error)) from error
        if op not in ('in', 'not in'):
            raise SyntaxFailure('unsupported DRG semantics: ' + op)
        left, right = node['left'], node['right']
        if source['sheet'] == 'DRG' and left == {'op': 'symbol', 'name': 'QTZD'}:
            names = membership_symbols(right)
            if names and set(names) <= {'CC', 'MCC'}:
                if right['op'] == 'collection':
                    if list_policy is None:
                        raise SyntaxFailure('CC/MCC union requires explicit list policy')
                    list_policy_used = True
                required_facts.add('drg.cc_mcc')
                args = [{'op': 'eq', 'field': 'drg.' + name.lower(), 'value': True}
                        for name in dict.fromkeys(names)]
                predicate = args[0] if len(args) == 1 else {'op': 'any', 'args': args}
                return {'op': 'not', 'arg': predicate} if op == 'not in' else predicate
        predicate, needs_policy = lower_membership(left, right, source['sha256'], index, used, list_policy)
        list_policy_used |= needs_policy
        return {'op': 'not', 'arg': predicate} if op == 'not in' else predicate
    try:
        predicate = lower(DRGParser(text).parse())
    except SyntaxFailure:
        return None  # No partial IR for a rule with unsupported subexpressions.
    sheet, n = source['sheet'], source['row']
    order_column = {'MDC': 'D', 'ADRG': 'E', 'DRG': 'F'}[sheet]
    priority = raw.get(order_column, '')
    if not str(priority).isdigit() or int(priority) < 1:
        return None
    ir = {'dsl_version': '0.1.0', 'id': row['id'], 'system': 'DRG', 'phase': sheet.lower(),
          'priority': int(priority), 'parent': raw.get('D') if sheet != 'MDC' else None,
          'when': predicate, 'action': {'type': 'candidate', 'target': raw['A']},
          'source': {k: source[k] for k in ('sha256', 'workbook', 'sheet')}}
    ir['source']['cells'] = [f'{col}{n}' for col in raw]
    return {'ir': ir, 'sets': {name: sorted(entry['codes']) for name, entry in used.items()},
            'demographic_bindings': used_bindings,
            'demographic_mapping_sha256': mapping_digest(demographic_mapping) if used_bindings else None,
            'list_policy_sha256': mapping_digest(list_policy) if list_policy_used else None,
            'list_policy': dict(list_policy) if list_policy_used else None,
            'count_policy': dict(count_policy) if count_policy_used else None,
            'count_policy_sha256': mapping_digest(count_policy) if count_policy_used else None,
            'required_fact_providers': sorted(required_facts),
            'set_sources': {name: {'sha256': entry['sha256'], 'workbook': entry['workbook'],
                                  'sheet': '集合', 'columns': ['A', 'B', 'D'],
                                  'rows': entry['rows'], 'type': entry['type']} for name, entry in used.items()},
            'source_map': {'/when': [f'C{n}']}, 'production_ready': False,
            'remaining_requirements': ['drg_hierarchy_execution', 'code_dictionary_binding', 'independent_grouping_cases'] + (['cc_mcc_policy_review'] if required_facts else []) + (['demographic_mapping_review', 'case_reference_point_validation'] if used_bindings else []) + (['list_membership_policy_review'] if list_policy_used else []) + (['count_policy_review', 'procedure_occurrence_validation'] if count_policy_used else [])}
