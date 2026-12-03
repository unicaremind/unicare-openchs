"""DIP candidate resolution for explicit, unconditional dominance policies.

This bounded execution slice does not infer phase order or implement eligibility,
conditional edges, alternate procedure views, or source-to-group certification.
"""
import json
import copy
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from jsonschema import Draft202012Validator
from runtime import evaluate_rule
from validate_profile import validate as validate_profile
from dip_conservative import ConservativeProvider, PROVIDER, FIELD, referenced

MAX_DIP_RULES = 10_000
MAX_EXPANDED_EDGES = 100_000
MAX_REACHABLE_PAIRS = 1_000_000
MAX_GRAPH_VISITS = 5_000_000
AUDIT_ONLY_SOURCE_SHEETS = frozenset({
    '五、不纳入分组的主要诊断', '五、不纳入分组的主要手术操作',
    '三、诊断辅助细分-烧伤类病种', '三、诊断辅助细分-肿瘤类病种',
    '三、诊断辅助细分-结核类病种', '附表—结核耐药诊断', '六、基层病种',
})


def dominance_graph(rules, profile):
    if len(rules) > MAX_DIP_RULES:
        raise ValueError(f'DIP graph resource limit exceeded: rules ({len(rules)} > {MAX_DIP_RULES})')
    errors = validate_profile(profile)
    if errors:
        raise ValueError('invalid DIP profile: ' + '; '.join(errors))
    if profile['system'] != 'DIP':
        raise ValueError('DIP execution requires a DIP profile')
    if profile['procedure_views'] != ['original'] or profile['unknown_policy'] != 'block':
        raise ValueError('unsupported DIP procedure views or unknown policy')
    schema = json.loads((Path(__file__).resolve().parents[1]/'schemas/rule-ir.schema.json').read_text())
    validator = Draft202012Validator(schema)
    by_id = {}
    by_phase = {phase: [] for phase in profile['phases']}
    for rule in rules:
        errors = list(validator.iter_errors(rule))
        if errors:
            raise ValueError('invalid DIP rule: ' + errors[0].message)
        if rule['system'] != 'DIP' or rule['phase'] not in by_phase or rule['parent'] is not None:
            raise ValueError('invalid DIP rule system, phase or parent')
        if rule['action']['type'] != 'candidate':
            raise ValueError('unsupported DIP action')
        if rule['source']['sheet'] in AUDIT_ONLY_SOURCE_SHEETS:
            raise ValueError('DIP source sheet has no executable semantic adapter: ' + rule['source']['sheet'])
        if referenced(rule['when']) and (PROVIDER not in profile['fact_providers'] or rule['phase'] != 'basic'):
            raise ValueError('conservative fact requires a declared provider and basic phase')
        if rule['id'] in by_id:
            raise ValueError('duplicate DIP rule id')
        by_id[rule['id']] = rule
        by_phase[rule['phase']].append(rule['id'])

    def resolve(reference):
        if reference.startswith('rule:'):
            rule_id = reference[5:]
            if rule_id not in by_id:
                raise ValueError('missing DIP coverage rule: ' + reference)
            return [rule_id]
        phase = reference[6:] if reference.startswith('phase:') else reference
        if phase not in by_phase:
            raise ValueError('missing DIP coverage phase: ' + reference)
        members = by_phase[phase]
        if not members:
            raise ValueError('DIP coverage phase has no executable rules: ' + phase)
        return members

    visits = 0
    def charge(amount):
        nonlocal visits
        if visits + amount > MAX_GRAPH_VISITS:
            raise ValueError('DIP graph resource limit exceeded: graph visits')
        visits += amount

    graph = {key: set() for key in by_id}
    expanded_edges = 0
    for edge in profile['coverage_edges']:
        if edge['relation'] != 'dominates' or edge['condition'] is not None:
            raise ValueError('unsupported DIP coverage relation or condition')
        if profile['entry_policy'] != 'profile_defined':
            raise ValueError('DIP dominance requires profile_defined entry policy')
        sources, targets = resolve(edge['from']), resolve(edge['to'])
        # Check work before attempting the Cartesian product, including repeats.
        charge(len(sources) * len(targets))
        for source in sources:
            for target in targets:
                if target not in graph[source]:
                    if expanded_edges == MAX_EXPANDED_EDGES:
                        raise ValueError('DIP graph resource limit exceeded: expanded edges')
                    graph[source].add(target)
                    expanded_edges += 1

    # Expanding rule/phase aliases can introduce cycles absent from the raw graph.
    closure = {}
    reachable_pairs = 0
    try:
        # Treat dominated nodes as dependencies, so their closures are ready first.
        for rule_id in TopologicalSorter(graph).static_order():
            charge(len(graph[rule_id]))
            if reachable_pairs + len(graph[rule_id]) > MAX_REACHABLE_PAIRS:
                raise ValueError('DIP graph resource limit exceeded: reachable pairs')
            reached = set(graph[rule_id])
            reachable_pairs += len(reached)
            for child in graph[rule_id]:
                charge(len(closure[child]))
                for descendant in closure[child]:
                    if descendant not in reached:
                        if reachable_pairs == MAX_REACHABLE_PAIRS:
                            raise ValueError('DIP graph resource limit exceeded: reachable pairs')
                        reached.add(descendant)
                        reachable_pairs += 1
            closure[rule_id] = reached
    except CycleError:
        raise ValueError('DIP expanded dominance graph must form a DAG') from None
    return closure


def group_dip(rules, facts, sets, profile, dictionaries=None, *, conservative_provider=None):
    graph = dominance_graph(rules, profile)
    assessment = None
    declared = PROVIDER in profile['fact_providers']
    if conservative_provider is not None and not declared:
        raise ValueError('DIP conservative provider must be declared in profile')
    if declared:
        if not isinstance(conservative_provider, ConservativeProvider):
            raise ValueError('DIP conservative execution requires source data and explicit policy')
        conservative_provider.validate_rule_sources(rules)
        assessment = conservative_provider.compute(facts)
        facts = dict(facts)
        facts[FIELD] = assessment['value']
        facts['_missing_paths'] = copy.deepcopy(facts.get('_missing_paths', {}))
        facts['_missing_paths'][FIELD] = assessment['missing_paths']
    ordered = sorted(enumerate(rules), key=lambda item: (item[1]['priority'], item[0]))
    trace = [evaluate_rule(rule, facts, sets, dictionaries) for _, rule in ordered]
    matched = [event for event in trace if event['outcome'] == 'matched']
    unknown = [event for event in trace if event['outcome'] == 'unknown']
    winners = [event for event in matched if not any(
        event['rule_id'] in graph[other['rule_id']] for other in matched)]
    unresolved = [event for event in unknown if not any(
        event['rule_id'] in graph[winner['rule_id']] for winner in winners)]
    if unresolved:
        status, reason, group = 'insufficient_data', ['RULE_UNKNOWN'], None
    elif len(winners) == 1:
        status, reason, group = 'grouped', [], winners[0]['target']
    elif winners:
        status, reason, group = 'ambiguous', ['MULTIPLE_CANDIDATES'], None
    else:
        status, reason, group = 'ungrouped', ['NO_MATCH'], None
    missing = {path for event in unresolved for path in event['missing_paths']}
    if assessment is not None:
        principal = assessment['principal_admissibility']
        blocked = (principal['reason'] == 'PRINCIPAL_OPERATION_MISSING' or
                   (principal.get('action') in ('restricted_principal', 'conditional_principal')
                    and principal['value'] is not True))
        gate = {'blocked': blocked, 'scope': 'principal_only',
                'candidate_status': status, 'candidate_group': group,
                'reason_codes': [], 'missing_paths': []}
        if blocked:
            gate['reason_codes'] = ['DIP_PRINCIPAL_OPERATION_REVIEW_REQUIRED']
            if principal['reason'] == 'PRINCIPAL_OPERATION_MISSING':
                gate['missing_paths'] = ['/case/principal_procedure', '/case/procedures_complete']
            elif principal['reason'] == 'CONDITIONAL_DIAGNOSIS_DICTIONARY_NOT_CONFIGURED':
                gate['missing_paths'] = ['/policy/dip-conservative/principal_condition']
            elif principal['reason'] == 'PRINCIPAL_DIAGNOSIS_MISSING':
                gate['missing_paths'] = ['/case/principal_diagnosis']
            else:
                gate['missing_paths'] = ['/policy/dip-conservative/restricted_or_conditional']
            # A dominance edge can resolve competing candidates, but cannot
            # waive source-bound principal-operation review. No operation is
            # deleted/reselected and this is not an official exclusion action.
            status, group = 'insufficient_data', None
            reason = list(dict.fromkeys(reason + gate['reason_codes']))
            missing.update(gate['missing_paths'])
        assessment['principal_review_gate'] = gate
    return {'status': status, 'group': group, 'reason_codes': reason, 'trace': trace,
            **({'fact_details': {'dip_conservative': assessment}} if assessment is not None else {}),
            'candidates': sorted({event['target'] for event in matched}),
            'missing_paths': sorted(missing),
            'candidate_resolution': {
                'winner_rule_ids': [event['rule_id'] for event in winners],
                'unresolved_rule_ids': [event['rule_id'] for event in unresolved],
                'dominated_by': {event['rule_id']: [winner['rule_id'] for winner in winners
                                                   if event['rule_id'] in graph[winner['rule_id']]]
                                 for event in matched + unknown if any(
                                     event['rule_id'] in graph[winner['rule_id']] for winner in winners)}}}
