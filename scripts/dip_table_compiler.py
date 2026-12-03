"""Source-bound draft lowering of DIP basic and merged core tables."""
import copy
import hashlib
import json
from pathlib import Path
from jsonschema import Draft202012Validator
from rule_syntax import dip_expression, SyntaxFailure
from dip_mixed_expression import parse_mixed_operation, row_hash

TABLES = {'四、基础规则下的核心病种': ('basic', 'JC', ('C', 'E')),
          '二、并项规则下的核心病种': ('merge', 'BX', ('C', 'E', 'G'))}
POLICY_SCHEMA = json.loads((Path(__file__).resolve().parents[1]/'schemas/dip-table-policy.schema.json').read_text())
POLICY_VALIDATOR = Draft202012Validator(POLICY_SCHEMA)


class TableLoweringError(ValueError):
    def __init__(self, code, cell, detail):
        super().__init__(detail)
        self.diagnostic = {'code': code, 'cell': cell, 'detail': detail}


def validate_table_policy(policy):
    errors = list(POLICY_VALIDATOR.iter_errors(policy))
    if errors:
        raise ValueError('invalid DIP table policy: ' + errors[0].message)


def is_table_row(row):
    return row['system'] == 'DIP' and row['kind'] == 'rule' and row['source']['sheet'] in TABLES


def lower_table(row, policy):
    """Reject the entire row if any source component cannot be represented."""
    if not is_table_row(row):
        raise ValueError('not a supported DIP table row')
    source, raw = row['source'], row['raw']
    phase, category, columns = TABLES[source['sheet']]
    number = source['row']
    def reject(code, column, detail):
        raise TableLoweringError(code, f'{column}{number}', detail)
    if policy is None:
        reject('S_DIP_TABLE_POLICY', 'C', 'explicit source-bound table policy required')
    validate_table_policy(policy)
    validate_table_policy(policy)
    if policy['source_sha256'] != source['sha256']:
        reject('E_DIP_POLICY_SOURCE', 'C', 'table policy source hash mismatch')
    if raw.get('A') != category or not str(raw.get('B', '')).isdigit():
        reject('E_DIP_TABLE_SHAPE', 'B', 'unexpected category or source sequence')
    allowed = set('ABCDEF' if phase == 'basic' else 'ABCDEFGH')
    if any(key not in allowed and str(value).strip() for key, value in raw.items()):
        reject('E_DIP_TABLE_SHAPE', 'A', 'additional populated columns require a table adapter')
    mixed_policy = policy.get('mixed_expression_policies', {}).get(row['id'])
    if mixed_policy is not None:
        if phase != 'merge' or mixed_policy['source_row_sha256'] != row_hash(raw):
            reject('E_DIP_MIXED_POLICY_BINDING', 'G', 'mixed policy requires the exact merged source row')
        try:
            mixed_expression = parse_mixed_operation(raw.get('G', ''), mixed_policy['precedence'])
        except SyntaxFailure as error:
            reject('E_DIP_MIXED_POLICY_BINDING', 'G', str(error))

    sets, source_map = {}, {}
    def lower_expression(node, kind, field, column):
        op = node['op']
        if op == 'code':
            code = node['value']
            if kind == 'DI' and code.endswith(('+', '*')):
                reject('S_DIP_PAIRED_DIAGNOSIS', column, 'diagnosis suffix requires explicit paired-code semantics')
            match = policy['diagnosis_match' if kind == 'DI' else 'procedure_match']
            if match == 'descendant':
                return {'op': 'code_descendant_of', 'field': field, 'code': code,
                        'dictionary': 'diagnosis' if kind == 'DI' else 'procedure'}
            set_id = row['id'] + ':' + column + ':' + code
            sets[set_id] = [code]
            return {'op': 'in_set' if field.startswith('principal_') else 'any_in_set',
                    'field': field, 'set': set_id}
        if op in ('alternatives', 'conjunction'):
            if op == 'conjunction' and field.startswith('principal_'):
                reject('S_DIP_OPERATION_SCOPE', column, 'conjunction cannot infer a list view from a scalar column')
            return {'op': 'any' if op == 'alternatives' else 'all',
                    'args': [lower_expression(child, kind, field, column) for child in node['args']]}
        if op == 'blank' and kind == 'OP':
            strategy = policy['principal_blank' if column == 'E' else 'related_blank']
            if strategy == 'reject':
                reject('S_DIP_BLANK_PROCEDURE', column, 'blank operation semantics not selected')
            if strategy == 'conservative_treatment':
                if phase != 'basic' or column != 'E':
                    reject('S_DIP_OPERATION_SCOPE', column, 'conservative treatment applies only to basic blank E')
                return {'op': 'eq', 'field': 'dip.conservative_eligible', 'value': True}
            if strategy == 'unrestricted':
                return {'op': 'literal', 'value': True}
            selected = {'no_principal_procedure': 'principal_procedure',
                        'no_procedures': 'all_procedures', 'no_related_procedures': field}[strategy]
            return {'op': 'is_empty', 'field': selected}
        reject('S_DIP_UNSUPPORTED_EXPRESSION', column, 'unsupported source expression: ' + op)

    predicates = []
    for column in columns:
        kind = 'DI' if column == 'C' else 'OP'
        field = 'principal_diagnosis' if column == 'C' else 'principal_procedure' if column == 'E' else policy['related_scope']
        try:
            expression = (mixed_expression if column == 'G' and mixed_policy is not None
                          else dip_expression(raw.get(column, ''), kind))
        except SyntaxFailure as error:
            code = 'E_MIXED_PRECEDENCE' if 'mixed + and |' in str(error) else 'E_DIP_EXPRESSION'
            reject(code, column, str(error))
        predicate = lower_expression(expression, kind, field, column)
        # Map every lowered child to its source cell, not just the whole rule.
        def record(node, pointer):
            source_map[pointer] = [f'{column}{number}']
            for index, child in enumerate(node.get('args', [])):
                record(child, pointer + '/args/' + str(index))
        record(predicate, '/when/args/' + str(len(predicates)))
        predicates.append(predicate)
    cells = list(dict.fromkeys([f'{column}{number}' for column in ('A', 'B') + columns]
                              + source['cells']))
    ir = {'dsl_version': '0.1.0', 'id': row['id'], 'system': 'DIP', 'phase': phase,
          'priority': int(raw['B']), 'parent': None, 'when': {'op': 'all', 'args': predicates},
          'action': {'type': 'candidate', 'target': 'source-candidate:' + row['id']},
          'source': {**{key: source[key] for key in ('workbook', 'sha256', 'sheet')}, 'cells': cells}}
    return {'ir': ir, 'sets': sets, 'source_map': source_map, 'production_ready': False,
            'table_policy': copy.deepcopy(policy),
            'source_row_sha256': hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True,
                                                         separators=(',', ':')).encode()).hexdigest(),
            'interpretation': {'phase': phase, 'source_sequence': raw['B'],
                               'principal_diagnosis_scope': 'principal_diagnosis',
                               'principal_procedure_scope': 'principal_procedure',
                               'related_procedure_scope': policy['related_scope'] if phase == 'merge' else None,
                               **({'mixed_expression_policy': copy.deepcopy(mixed_policy)} if mixed_policy else {})},
            'remaining_requirements': ['table_semantics_review', 'code_dictionary_binding',
                                       'candidate_priority_review', 'eligibility_rules',
                                       'official_combination_identity', 'independent_grouping_cases'] +
                                      (['dip.conservative', 'conservative_treatment_policy_review']
                                       if any(p.get('field') == 'dip.conservative_eligible' for p in predicates) else [])}
