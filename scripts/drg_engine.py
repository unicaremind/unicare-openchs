"""Explicit DRG control flow. This module does not infer official policies."""
import json
import copy
from collections import defaultdict
from pathlib import Path

from jsonschema import Draft202012Validator
from runtime import evaluate_rule
from cc_mcc import referenced_facts

ROOT = Path(__file__).resolve().parents[1]


def validate_plan(rules, plan):
    for name, value in [('drg-execution-plan', plan)]:
        Draft202012Validator(json.loads((ROOT/f'schemas/{name}.schema.json').read_text())).validate(value)
    rule_validator = Draft202012Validator(json.loads((ROOT/'schemas/rule-ir.schema.json').read_text()))
    ids, nodes, priorities = {}, {}, set()
    children = defaultdict(list)
    for rule in rules:
        rule_validator.validate(rule)
        phase = rule['phase']
        if rule['system'] != 'DRG' or phase not in ('mdc', 'adrg', 'drg') or rule['action']['type'] != 'candidate':
            raise ValueError('DRG plan accepts only DRG hierarchy candidate rules')
        if phase != 'drg' and referenced_facts(rule['when']):
            raise ValueError('CC/MCC facts are available only at the terminal DRG stage')
        key = (phase, rule['action']['target'])
        priority = (phase, rule['parent'], rule['priority'])
        if rule['id'] in ids or key in nodes or priority in priorities:
            raise ValueError('duplicate DRG rule, target or sibling priority')
        ids[rule['id']] = rule
        nodes[key] = rule
        priorities.add(priority)
        children[(phase, rule['parent'])].append(rule)
    for rule in rules:
        phase, parent = rule['phase'], rule['parent']
        if phase == 'mdc':
            if parent is not None:
                raise ValueError('MDC parent must be null')
        elif ({'adrg': 'mdc', 'drg': 'adrg'}[phase], parent) not in nodes:
            raise ValueError('missing DRG hierarchy parent: ' + str(parent))
    for identifier in plan.get('terminal_outcomes', {}):
        if identifier not in ids or ids[identifier]['phase'] != 'drg':
            raise ValueError('terminal outcome must reference a DRG rule: ' + identifier)
    defaults = set(plan['default_drg_rule_ids'])
    requirements = plan.get('default_predecessor_rule_ids')
    if requirements is not None and set(requirements) != defaults:
        raise ValueError('default predecessor declarations must cover exactly the defaults')
    for identifier in defaults:
        rule = ids.get(identifier)
        if rule is None or rule['phase'] != 'drg' or rule['when'] != {'op': 'literal', 'value': True}:
            raise ValueError('default must reference a literal-true DRG rule')
        siblings = children[('drg', rule['parent'])]
        if max(siblings, key=lambda r: r['priority'])['id'] != identifier:
            raise ValueError('default DRG must be last in source priority')
        if requirements is not None:
            actual = [r['id'] for r in sorted(siblings, key=lambda r: r['priority']) if r['id'] != identifier]
            if requirements[identifier] != actual:
                raise ValueError('default predecessor rules missing or reordered: ' + identifier)
    for rule in rules:
        if rule['phase'] == 'drg' and rule['when'] == {'op': 'literal', 'value': True} and rule['id'] not in defaults:
            raise ValueError('literal-true DRG requires an explicit default declaration')
    if not children[('mdc', None)]:
        raise ValueError('DRG plan needs an MDC entry')
    return {key: sorted(value, key=lambda r: r['priority']) for key, value in children.items()}


def group_drg(rules, case, sets, plan, dictionaries=None, cc_mcc=None):
    children = validate_plan(rules, plan)
    if any(referenced_facts(r['when']) for r in rules) and cc_mcc is None:
        raise ValueError('DRG rules require a configured CC/MCC provider')
    return _execute(rules, case, sets, plan, dictionaries, cc_mcc, children)


def prepare_drg(rules, sets, plan, dictionaries=None, cc_mcc=None):
    """Own a private validated snapshot; return a reusable, per-case executor."""
    rules, sets, plan, dictionaries, cc_mcc = copy.deepcopy((rules, sets, plan, dictionaries, cc_mcc))
    children = validate_plan(rules, plan)
    if any(referenced_facts(r['when']) for r in rules) and cc_mcc is None:
        raise ValueError('DRG rules require a configured CC/MCC provider')

    def run(case):
        # Source dictionaries in trace must not expose the private plan to mutation.
        return copy.deepcopy(_execute(rules, case, sets, plan, dictionaries, cc_mcc, children))
    return run


def _execute(rules, case, sets, plan, dictionaries, cc_mcc, children):
    trace, visited, hierarchy = [], set(), {}
    fact_details = {}

    def evaluate(rule):
        event = evaluate_rule(rule, case, sets, dictionaries)
        trace.append(event)
        visited.add(rule['id'])
        return event['outcome']

    def select(phase, parent):
        for rule in children.get((phase, parent), []):
            outcome = evaluate(rule)
            if outcome in ('matched', 'unknown'):
                return rule, outcome
        return None, 'not_matched'

    def finish(status, reason, target=None, terminal_target=None):
        missing = sorted({p for event in trace if event['outcome'] == 'unknown' for p in event['missing_paths']})
        for rule in sorted(rules, key=lambda r: (('mdc', 'adrg', 'drg').index(r['phase']), r['priority'])):
            if rule['id'] not in visited:
                trace.append({'rule_id': rule['id'], 'phase': rule['phase'], 'source': rule['source'],
                              'outcome': 'skipped', 'matched': None, 'target': None, 'missing_paths': []})
        return {'status': status, 'group': target, 'reason_codes': [reason] if reason else [],
                'trace': trace, 'candidates': [target] if target else [],
                'missing_paths': missing, 'hierarchy': dict(hierarchy), 'fact_details': fact_details,
                **({'terminal_target': terminal_target} if terminal_target is not None else {})}

    for mdc in children.get(('mdc', None), []):
        outcome = evaluate(mdc)
        if outcome == 'unknown':
            return finish('insufficient_data', 'MDC_UNKNOWN')
        if outcome != 'matched':
            continue
        hierarchy['mdc'] = mdc['action']['target']
        adrg, outcome = select('adrg', hierarchy['mdc'])
        if outcome == 'unknown':
            return finish('insufficient_data', 'ADRG_UNKNOWN')
        if adrg is None:
            if plan['no_adrg_match'] == 'continue_mdc':
                hierarchy.clear()
                continue
            return finish('ungrouped', 'NO_ADRG_MATCH')
        hierarchy['adrg'] = adrg['action']['target']
        if any(referenced_facts(r['when']) for r in children.get(('drg', hierarchy['adrg']), [])):
            derived = cc_mcc.compute(case)
            case = dict(case, **derived['values'])
            case['_missing_paths'] = {**case.get('_missing_paths', {}), **derived['missing_paths']}
            fact_details['cc_mcc'] = derived
        drg, outcome = select('drg', hierarchy['adrg'])
        if outcome == 'unknown':
            return finish('insufficient_data', 'DRG_UNKNOWN')
        if drg is None:
            return finish('ungrouped', 'NO_DRG_MATCH')
        terminal_outcome = plan.get('terminal_outcomes', {}).get(drg['id'])
        if terminal_outcome is not None:
            return finish(terminal_outcome['status'], terminal_outcome['reason_code'],
                          terminal_target=drg['action']['target'])
        return finish('grouped', None, drg['action']['target'])
    return finish('ungrouped', 'NO_MDC_MATCH')
