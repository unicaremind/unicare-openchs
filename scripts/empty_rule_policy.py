"""Explicit terminal defaults for draft review; never infer empty entry rules."""
import copy
from collections import defaultdict

from demographic_mapping import mapping_digest


def validate_empty_policy(policy):
    if not isinstance(policy, dict) or set(policy) != {'source_sha256', 'status', 'default_drg_rule_ids'}:
        raise ValueError('invalid empty rule policy envelope')
    digest = policy['source_sha256']
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('invalid empty rule source hash')
    ids = policy['default_drg_rule_ids']
    if policy['status'] != 'draft' or not isinstance(ids, list) or any(not isinstance(x, str) or not x for x in ids):
        raise ValueError('empty rule policy requires draft status and explicit rule IDs')
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate default rule ID')


def compile_defaults(rows, candidates, policy):
    if policy is None:
        return [], []
    validate_empty_policy(policy)
    source_rows = {r['id']: r for r in rows if r['system'] == 'DRG' and r['kind'] == 'rule'}
    siblings = defaultdict(list)
    for row in source_rows.values():
        if row['source']['sheet'] == 'DRG' and row['source']['sha256'] == policy['source_sha256']:
            siblings[row['raw'].get('D')].append(row)
    compiled = {c['ir']['id']: c['ir'] for c in candidates}
    selected = []
    # Validate every requested binding before generating any output.
    for identifier in policy['default_drg_rule_ids']:
        row = source_rows.get(identifier)
        if row is None or row['source']['sha256'] != policy['source_sha256']:
            raise ValueError('missing or source-mismatched default: ' + identifier)
        if row['source']['sheet'] != 'DRG' or row['raw'].get('C', '').strip():
            raise ValueError('default must reference an empty terminal DRG: ' + identifier)
        if any(d['code'] != 'S_EMPTY_RULE' and d.get('severity') in ('error', 'semantic_blocker') for d in row.get('diagnostics', [])):
            raise ValueError('default has additional unresolved source semantics: ' + identifier)
        family = siblings[row['raw'].get('D')]
        priorities = [r['raw'].get('F', '') for r in family]
        if (not row['raw'].get('D') or any(not str(p).isdigit() or int(p) < 1 for p in priorities)
                or len({int(p) for p in priorities}) != len(priorities)):
            raise ValueError('invalid default sibling priorities or parent: ' + identifier)
        if int(row['raw']['F']) != max(map(int, priorities)):
            raise ValueError('default must be last among all source siblings: ' + identifier)
        selected.append((row, sorted(family, key=lambda r: int(r['raw']['F']))))
    lowered, rejected = [], []
    for row, family in selected:
        predecessors = [r for r in family if r['id'] != row['id']]
        missing = [r['id'] for r in predecessors if r['id'] not in compiled]
        if missing:
            rejected.append({'id': row['id'], 'code': 'E_DEFAULT_PREDECESSOR_NOT_COMPILED', 'rule_ids': missing})
            continue
        for previous in predecessors:
            ir = compiled[previous['id']]
            if (ir['system'] != 'DRG' or ir['phase'] != 'drg' or ir['parent'] != row['raw']['D']
                    or ir['priority'] != int(previous['raw']['F']) or ir['source']['sha256'] != policy['source_sha256']
                    or ir['action'] != {'type': 'candidate', 'target': previous['raw']['A']}):
                raise ValueError('default predecessor binding mismatch: ' + previous['id'])
        source, raw = row['source'], row['raw']
        cell = 'C' + str(source['row'])
        ir = {'dsl_version': '0.1.0', 'id': row['id'], 'system': 'DRG', 'phase': 'drg',
              'priority': int(raw['F']), 'parent': raw['D'], 'when': {'op': 'literal', 'value': True},
              'action': {'type': 'candidate', 'target': raw['A']},
              'source': {k: source[k] for k in ('sha256', 'workbook', 'sheet')}}
        ir['source']['cells'] = sorted(set(source['cells']) | {cell})
        lowered.append({'ir': ir, 'sets': {}, 'set_sources': {}, 'required_fact_providers': [],
                        'source_map': {'/when': [cell]}, 'empty_rule_policy': copy.deepcopy(policy),
                        'empty_rule_policy_sha256': mapping_digest(policy),
                        'default_predecessor_rule_ids': [r['id'] for r in predecessors],
                        'production_ready': False,
                        'remaining_requirements': ['empty_rule_policy_review', 'drg_hierarchy_execution',
                                                   'code_dictionary_binding', 'independent_grouping_cases']})
    return lowered, rejected
