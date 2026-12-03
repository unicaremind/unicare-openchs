"""Bounded source-derived DRG witnesses, executed through the package boundary.

This measures observed reachability under research assumptions, never correctness.
"""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import importlib.util
import itertools
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import canonical_json, file_digest
from batch_runner import prepare_package
from case_adapter import adapt_case
from execution_identity import execution_identity
from load_package import _group_loaded
from runtime import evaluate

spec = importlib.util.spec_from_file_location('hierarchy_cases', Path(__file__).with_name('hierarchy-cases.py'))
hierarchy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hierarchy)
MAX_ATTEMPTS = 3000
MAX_REPAIR_ATTEMPTS = 100_000


def repair_variants(base, rules, sets):
    """Try alternative source codes; do not equate failed search with impossibility."""
    atoms = [atom for rule in rules for atom in hierarchy.leaves(rule['when'])]
    def codes(fields):
        return sorted({code for expr, negated in atoms if not negated
                       and expr.get('field') in fields and 'set' in expr for code in sets[expr['set']]})
    diagnoses = list(dict.fromkeys([base['principal_diagnosis']] + codes(['principal_diagnosis'])))
    procedures = list(dict.fromkeys([base['principal_procedure']] + codes(['principal_procedure'])))
    secondary = [base['secondary_diagnoses'], []] + [[code] for code in codes(['secondary_diagnoses', 'all_diagnoses'])]
    for diagnosis, other, procedure in itertools.product(diagnoses, secondary, procedures):
        yield dict(base, principal_diagnosis=diagnosis, secondary_diagnoses=other, principal_procedure=procedure)


def complication_seeds(case, loaded):
    yield {'case': case}
    provider = loaded['cc_mcc']
    if provider is None:
        return
    for category in ('CC', 'MCC'):
        for code, entry in sorted(provider.data['entries'].items()):
            if (entry['category'] == category and code != case['principal_diagnosis']
                    and case['principal_diagnosis'] not in provider.exclusions.get(entry['exclusion'], {})):
                yield {'case': dict(case, secondary_diagnoses=list(dict.fromkeys(case['secondary_diagnoses'] + [code])))}
                break


def numeric_values(field, base, atoms):
    values = [base[field]] if field in base else []
    for expr, _ in atoms:
        value = expr.get('value')
        if expr.get('field') == field and type(value) in (int, float):
            values.extend(x for x in (value - 1, value, value + 1) if x >= 0)
    return list(dict.fromkeys(values))


def variants(seeds, target, siblings, sets):
    """Deterministic finite search; no fabricated positive CC/MCC facts."""
    atoms = [atom for rule in siblings for atom in hierarchy.leaves(rule['when'])]
    own_atoms = hierarchy.leaves(target['when'])
    for seed in seeds:
        base = seed['case']
        procedures = [base['secondary_procedures']]
        for expr, negated in own_atoms:
            if not negated and expr.get('field') in ('all_procedures', 'secondary_procedures') and 'set' in expr:
                for code in sorted(sets[expr['set']])[:3]:
                    procedures.append(list(dict.fromkeys(base['secondary_procedures'] + [code])))
        for age, days, weight, sex, ops in itertools.product(
                numeric_values('age', base, atoms), numeric_values('age_days', base, atoms),
                numeric_values('birth_weight', base, atoms),
                list(dict.fromkeys([base['sex'], 'male', 'female'])), procedures):
            case = dict(base, age=age, age_days=days, birth_weight=weight, sex=sex, secondary_procedures=ops)
            # Keep coarse synthetic demographics plausible; this is not a date adapter.
            if age != base['age']:
                case['age_days'] = 10 if age == 0 else age * 365
            yield case


def local_match(loaded, rule, parents, case):
    facts = adapt_case(case)
    for parent in parents:
        if evaluate(parent['when'], facts, loaded['sets'], loaded['dictionaries']) is not True:
            return False, facts
    if loaded['cc_mcc'] is not None:
        facts.update(loaded['cc_mcc'].compute(facts)['values'])
    return evaluate(rule['when'], facts, loaded['sets'], loaded['dictionaries']) is True, facts


def outcome_for(rule, result, by_node):
    events = {event['rule_id']: event for event in result['trace']}
    event = events.get(rule['id'])
    details = result['details']
    actual = {'actual_status': result['status'], 'actual_group': result['group'],
              'actual_mdc': details.get('mdc'), 'actual_adrg': details.get('adrg'),
              'actual_terminal': details.get('terminal_target', result['group'])}
    if event is not None and event['outcome'] == 'matched':
        return {'classification': 'reached', 'blocking_rule_id': None, **actual}
    if rule['phase'] == 'drg' and details.get('adrg') == rule['parent']:
        blocker = next((e['rule_id'] for e in result['trace'] if e['phase'] == 'drg'
                        and e['outcome'] in ('matched', 'unknown')), None)
    elif rule['phase'] == 'adrg' and details.get('mdc') == rule['parent']:
        blocker = next((e['rule_id'] for e in result['trace'] if e['phase'] == 'adrg'
                        and e['outcome'] in ('matched', 'unknown')), None)
    else:
        blocker = by_node.get(('adrg', details.get('adrg')), {}).get('id')
        if blocker is None:
            blocker = by_node.get(('mdc', details.get('mdc')), {}).get('id')
    classification = ('unknown_blocked' if result['status'] == 'insufficient_data'
                      else 'preempted' if blocker is not None else 'local_witness_not_selected')
    return {'classification': classification, 'blocking_rule_id': blocker, **actual}


def audit(package, output, *, max_attempts=MAX_ATTEMPTS, progress=None):
    if type(max_attempts) is not int or not 1 <= max_attempts <= MAX_ATTEMPTS:
        raise ValueError('invalid witness search budget')
    loaded = prepare_package(package, ['drg.cc_mcc'], 'research', None)
    if loaded['manifest']['system'] != 'DRG':
        raise ValueError('DRG package required')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError('use an empty coverage output directory')
    seeds, seed_gaps = hierarchy.generate(Path(package), loaded=loaded)
    rules = loaded['rules']
    by_node = {(r['phase'], r['action']['target']): r for r in rules}
    by_parent = defaultdict(list)
    for rule in rules:
        by_parent[(rule['phase'], rule['parent'])].append(rule)
    states = {r['id']: {'rule_id': r['id'], 'phase': r['phase'], 'target': r['action']['target'],
                        'source': r['source'], 'classification': 'no_witness_found', 'witness_id': None,
                        'attempts': 0, 'observations': []} for r in rules}
    seed_by_adrg = defaultdict(list)
    cache = {}
    totals = Counter()
    selected_mdcs = set()

    with (output/'cases.jsonl').open('w') as case_stream, (output/'observations.jsonl').open('w') as observations:
        def execute(case, intended):
            key = hashlib.sha256(canonical_json(case)).hexdigest()
            if key in cache:
                result, witness = cache[key]
            else:
                result = _group_loaded(loaded, case, mode='research')
                if result.get('trace_truncated') and not result['details']['trace_summary']['decision_events_complete']:
                    raise ValueError('coverage requires all matched/unknown decision events')
                # Retain only path evidence in the dedup cache, not thousands of
                # skipped events and per-case CC/MCC source dictionaries.
                result = {**{key: result[key] for key in ('status', 'group')},
                          'trace': [event for event in result['trace'] if event['outcome'] in ('matched', 'unknown')],
                          'details': {key: result['details'][key] for key in ('mdc', 'adrg', 'terminal_target')
                                      if key in result['details']}}
                witness = f'witness-{len(cache)+1:05d}'
                cache[key] = (result, witness)
                case_stream.write(json.dumps({'id': witness, 'case': case, 'synthetic_only': True,
                                               'artifact_hash': loaded['artifact_hash']}, ensure_ascii=False)+'\n')
                totals[result['status']] += 1
                if result['details'].get('mdc'):
                    selected_mdcs.add(result['details']['mdc'])
                for event in result['trace']:
                    if event['outcome'] == 'matched':
                        state = states[event['rule_id']]
                        if state['classification'] != 'reached':
                            state.update(classification='reached', witness_id=witness)
            observed = outcome_for(intended, result, by_node)
            observations.write(json.dumps({'witness_id': witness, 'intended_rule_id': intended['id'],
                                            'matched_rule_ids': [e['rule_id'] for e in result['trace'] if e['outcome'] == 'matched'],
                                            **observed})+'\n')
            state = states[intended['id']]
            if state['classification'] != 'reached':
                state['classification'] = observed['classification']
            if len(state['observations']) < 3:
                state['observations'].append({'witness_id': witness, **observed})
            return observed

        for index, seed in enumerate(seeds):
            seed_by_adrg[seed['intended_adrg']].append(seed)
            rule = by_node[('adrg', seed['intended_adrg'])]
            execute(seed['case'], rule)
            if progress and index % 100 == 0:
                progress({'stage': 'adrg', 'processed': index, 'total': len(seeds)})

        for state in states.values():
            state['after_seed_classification'] = state['classification']

        # A local ADRG witness can be stolen by an earlier sibling. Search codes
        # from this rule and its parent, while explicitly failing earlier siblings.
        def repair(rule, parents, base):
            state = states[rule['id']]
            state['repair_attempts'] = 0
            full_routes = 0
            lineage = parents + [rule]
            earlier = [candidate for selected in lineage
                       for candidate in by_parent[(selected['phase'], selected['parent'])]
                       if selected['phase'] != 'mdc' and candidate['priority'] < selected['priority']]
            for case in repair_variants(base, lineage, loaded['sets']):
                if state['repair_attempts'] >= MAX_REPAIR_ATTEMPTS or full_routes >= 16:
                    break
                state['repair_attempts'] += 1
                matched, facts = local_match(loaded, rule, parents, case)
                if not matched or any(evaluate(r['when'], facts, loaded['sets'], loaded['dictionaries']) is not False
                                      for r in earlier):
                    continue
                full_routes += 1
                if execute(case, rule)['classification'] == 'reached':
                    return case
            return None

        for rule in [r for r in rules if r['phase'] == 'adrg' and states[r['id']]['classification'] != 'reached']:
            parent = by_node[('mdc', rule['parent'])]
            available = seed_by_adrg[rule['action']['target']]
            if not available:
                continue
            repaired = repair(rule, [parent], available[0]['case'])
            if repaired is not None:
                additions = list(complication_seeds(repaired, loaded))
                seed_by_adrg[rule['action']['target']] = additions + available
                for seed in additions:
                    execute(seed['case'], rule)
            if progress:
                progress({'stage': 'adrg_repair', 'target': rule['action']['target'],
                          'classification': states[rule['id']]['classification']})

        terminals = [r for r in rules if r['phase'] == 'drg']
        for index, rule in enumerate(terminals):
            state = states[rule['id']]
            if state['classification'] == 'reached':
                continue
            parent = by_node[('adrg', rule['parent'])]
            mdc = by_node[('mdc', parent['parent'])]
            siblings = sorted(by_parent[('drg', rule['parent'])], key=lambda r: r['priority'])
            predecessors = [r for r in siblings if r['priority'] < rule['priority']]
            fallback = None
            for case in variants(seed_by_adrg[rule['parent']], rule, siblings, loaded['sets']):
                if state['attempts'] >= max_attempts:
                    break
                state['attempts'] += 1
                matched, facts = local_match(loaded, rule, [mdc, parent], case)
                if not matched:
                    continue
                if fallback is None:
                    fallback = case
                if any(evaluate(r['when'], facts, loaded['sets'], loaded['dictionaries']) is not False
                       for r in predecessors):
                    continue
                execute(case, rule)
                # One eligible witness tests the full route; repair is a separate stage.
                break
            if state['classification'] == 'no_witness_found' and fallback is not None:
                execute(fallback, rule)
            if state['classification'] != 'reached' and fallback is not None:
                repair(rule, [mdc, parent], fallback)
            if progress and index % 50 == 0:
                progress({'stage': 'terminal', 'processed': index, 'total': len(terminals)})

    summary = {'complete': True, 'production_ready': False, 'independent_gold_standard': False,
               'source_sha256': loaded['manifest']['source_sha256'], 'artifact_hash': loaded['artifact_hash'],
               'execution_identity': execution_identity(), 'max_attempts_per_terminal': max_attempts,
               'max_repair_attempts_per_node': MAX_REPAIR_ATTEMPTS, 'max_repair_routes_per_node': 16,
               'generator_sha256': {p.name: file_digest(p) for p in
                                     (Path(__file__), Path(hierarchy.__file__))},
               'cases': len(cache), 'status_counts': dict(sorted(totals.items())),
               'selected_mdc_targets': sorted(selected_mdcs),
               'seed_gaps': seed_gaps, 'coverage': {},
               'limits': ['synthetic witnesses, not independent expected outcomes',
                          'no witness is not proof of unreachability',
                          'matched MDC includes attempted entries that may later fall through',
                          'finite code sampling and demographic/complication variants, not exhaustive search',
                          'no OpenDRG execution or equivalence claim in this run']}
    for phase in ('mdc', 'adrg', 'drg'):
        subset = [state for state in states.values() if state['phase'] == phase]
        summary['coverage'][phase] = {'compiled': len(subset),
                                      'counts': dict(sorted(Counter(s['classification'] for s in subset).items()))}
    ledger = output/'node-coverage.json'
    ledger.write_text(json.dumps(list(states.values()), ensure_ascii=False, indent=2)+'\n')
    summary['output_sha256'] = {p.name: file_digest(p) for p in
                               (output/'cases.jsonl', output/'observations.jsonl', ledger)}
    (output/'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--max-attempts', type=int, default=MAX_ATTEMPTS)
    args = parser.parse_args()
    report = audit(args.package, args.output, max_attempts=args.max_attempts,
                   progress=lambda item: print(json.dumps(item), file=sys.stderr, flush=True))
    print(json.dumps(report, ensure_ascii=False))
