"""Build MDCE or all-MDC source-bound research packages; no production registration."""
import argparse
import copy
import re
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash
from drg_compiler import collect_sets, compile_drg
from empty_rule_policy import compile_defaults
from cc_mcc import compile_cc_data
from load_package import CaseInputError, load_package, _group_loaded

SOURCE_HASH = 'aae8c10f7a5bb5317898c5ef763b7beeec1d7f863da286269d4dc4dd186e2e1f'


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)+'\n')


def build(rows, output, *, full=False, count_mode="unique_codes"):
    """Compile every non-placeholder MDCE source row or fail; preserve exclusions explicitly."""
    if not full and count_mode != 'unique_codes':
        raise ValueError('count-mode experiment requires --all-mdc')
    selected = [r for r in rows if r['system'] == 'DRG' and r['kind'] == 'rule' and (
        full or (r['source']['sheet'] == 'MDC' and r['raw']['A'] == 'MDCE') or
        (r['source']['sheet'] == 'ADRG' and r['raw'].get('D') == 'MDCE') or
        (r['source']['sheet'] == 'DRG' and r['raw'].get('E') == 'MDCE'))]
    if not selected or {r['source']['sha256'] for r in selected} != {SOURCE_HASH}:
        raise ValueError('MDCE study requires the pinned source snapshot')
    # Named exclusions, not a blanket "skip unsupported/empty" path.
    placeholders = {'000', '0000'} | {letter + suffix for letter in 'BCDEFGHIJKLMNOPQRSTUVWXY' for suffix in ('00', '000')} if full else {'E00', 'E000'}
    excluded = [r for r in selected if r['raw']['A'] in placeholders]
    if {r['raw']['A'] for r in excluded} != placeholders:
        raise ValueError('placeholder inventory changed')
    scoped = [r for r in selected if r not in excluded]
    mapping = {'source_sha256': SOURCE_HASH, 'status': 'draft', 'bindings': {
        'NL': {'field': 'age', 'unit': 'completed_years', 'reference_point': 'discharge'}}}
    if full:
        mapping['bindings'].update({'XSRTL': {'field': 'age_days', 'unit': 'days', 'reference_point': 'discharge'},
          'XSRTZ': {'field': 'birth_weight', 'unit': 'grams', 'reference_point': 'birth'},
          'XB': {'field': 'sex', 'values': {'1': 'male', '2': 'female'}}})
    count_policy = {'source_sha256': SOURCE_HASH, 'status': 'draft', 'count_mode': count_mode}
    list_policy = {'source_sha256': SOURCE_HASH, 'status': 'draft', 'list_quantifier': 'any',
                   'field_collection': 'union', 'set_collection': 'union'}
    defaults = {'source_sha256': SOURCE_HASH, 'status': 'draft', 'default_drg_rule_ids': [
        r['id'] for r in scoped if r['source']['sheet'] == 'DRG' and not r['raw'].get('C', '').strip()]}
    index = collect_sets(rows)
    candidates = []
    for row in scoped:
        if row['id'] in defaults['default_drg_rule_ids']:
            continue
        candidate = compile_drg(row, index, demographic_mapping=mapping, list_policy=list_policy,
                                count_policy=count_policy if full else None)
        if full and row['id'] in ('DRG:MDC:3', 'DRG:ADRG:539'):
            expected = {'DRG:MDC:3': ('MDCA', ''), 'DRG:ADRG:539': ('ZZ1', '1')}[row['id']]
            if (row['raw']['A'], row['raw'].get('C', '').strip()) != expected:
                raise ValueError('explicit research constant changed')
            probe = copy.deepcopy(row)
            probe['raw']['C'] = 'ZYZD in DI_E00'
            candidate = compile_drg(probe, index)
            candidate['ir']['when'] = {'op': 'literal', 'value': True}
            candidate['sets'] = {}
            candidate['set_sources'] = {}
            candidate['research_override'] = 'explicit MDCA entry / ZZ1 fallback constant'
        if candidate is None:
            raise ValueError('MDCE source row not compiled: '+row['id'])
        candidates.append(candidate)
    default_candidates, rejections = compile_defaults(scoped, candidates, defaults)
    if rejections:
        raise ValueError('MDCE default predecessors missing: '+str(rejections))
    candidates.extend(default_candidates)
    if {c['ir']['id'] for c in candidates} != {r['id'] for r in scoped}:
        raise ValueError('MDCE row coverage incomplete')
    rules = [c['ir'] for c in candidates]
    rules.sort(key=lambda r: (['mdc', 'adrg', 'drg'].index(r['phase']), r['parent'] or '', r['priority']))
    sets = {}
    for candidate in candidates:
        for name, members in candidate['sets'].items():
            if name in sets and sets[name] != members:
                raise ValueError('conflicting named set: '+name)
            sets[name] = members
    qy_ids = [r['id'] for r in rules if r['phase'] == 'drg' and re.fullmatch('[A-Z]QY', r['action']['target'])]
    plan = {'selection': 'ordered_first_match', 'no_adrg_match': 'continue_mdc' if full else 'stop',
            'default_drg_rule_ids': defaults['default_drg_rule_ids'],
            'default_predecessor_rule_ids': {c['ir']['id']: c['default_predecessor_rule_ids'] for c in default_candidates},
            'terminal_outcomes': {key: {'status': 'ambiguous', 'reason_code': 'RESEARCH_QY_TERMINAL' if full else 'RESEARCH_EQY_TERMINAL'} for key in qy_ids}}
    cc_policy = {'status': 'draft', 'source_sha256': SOURCE_HASH, 'exclusion_subject': 'principal_diagnosis', 'principal_duplicate': 'exclude',
                 'no_exclusion': 'retain', 'matching': 'exact'}
    study = 'all-mdc' if full else 'mdce'
    profile = {'profile_id': 'research.'+study, 'system': 'DRG', 'version': '3.0', 'dictionary_match': 'exact',
               'count_mode': count_mode, 'unknown_policy': 'block', 'default_rule_policy': 'explicit_last',
               'entry_policy': 'ordered_first_match', 'procedure_views': ['original'], 'phases': ['mdc', 'adrg', 'drg'],
               'coverage_edges': [], 'fact_providers': ['drg.cc_mcc'], 'evidence': ['research-assumptions.json'], 'status': 'draft'}
    coverage = [{'id': r['id'], 'source': r['source'], 'decision': 'excluded_placeholder' if r in excluded else 'compiled',
                 'diagnostics': r.get('diagnostics', [])} for r in selected]
    assumptions = {'scope': 'All 26 MDCs; source priority; explicit MDCA and ZZ1 constants; continue on no ADRG' if full else 'MDCE only; earlier MDCs and cross-MDC routing not implemented by this slice',
                   'production_ready': False, 'status': 'research_assumptions_not_approved',
                   'demographics': mapping, 'list_policy': list_policy, 'empty_policy': defaults,
                   'cc_policy': cc_policy, 'count_policy': count_policy if full else None, 'terminal_outcomes': plan['terminal_outcomes'],
                   'excluded_source_ids': [r['id'] for r in excluded],
                   'limitations': ['Age reference point is a study assumption', 'Code dictionary versions unverified',
                                   'Default/CC/QY policies are experimental, not signed semantic decisions',
                                   'No official gold-standard verification']}
    if full:
        assumptions['constant_overrides'] = [
            {'id': 'DRG:MDC:3', 'original_expression': '', 'interpretation': 'unconditional MDCA entry; continue if no ADRG'},
            {'id': 'DRG:ADRG:539', 'original_expression': '1', 'interpretation': 'unconditional ZZ1 after earlier source siblings fail'}]
        assumptions['routing_order'] = [r['action']['target'] for r in rules if r['phase'] == 'mdc']
        assumptions['qy_policy'] = 'All source QY terminal rows are experimental ambiguous outcomes; not a published semantic approval'
    else:
        assumptions.pop('count_policy')
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError('use an empty output package directory to avoid mixing stale artifacts')
    for name, value in [('sets.json', sets), ('semantic-profile.json', profile), ('drg-execution-plan.json', plan),
                        ('demographic-mapping.json', mapping),
                        ('cc-mcc-policy.json', cc_policy), ('cc-mcc-data.json', compile_cc_data(rows)),
                        ('research-assumptions.json', assumptions), ('source-coverage.json', coverage),
                        ('source-map.json', [{'id': c['ir']['id'], 'source_map': c['source_map'],
                                              'set_sources': c.get('set_sources', {})} for c in candidates])]:
        write(out/name, value)
    (out/'rules.jsonl').write_text(''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in rules))
    manifest = {'system': 'DRG', 'rule_version': '3.0', 'package_revision': 'research.'+study+'.1',
                'region': 'research-only', 'care_setting': 'all-MDC-research' if full else 'MDCE-slice', 'engine_version': '0.0.0',
                'compiler_version': '0.3.0', 'dsl_version': '0.1.0', 'case_schema_version': '1.0-draft',
                'source_sha256': [SOURCE_HASH], 'artifact_hash': '0'*64, 'effective_from': None, 'effective_until': None,
                'code_dictionary_versions': {'diagnosis': 'unverified', 'procedure': 'unverified'},
                'code_dictionary_systems': {'diagnosis': 'research-input', 'procedure': 'research-input'},
                'semantic_profile': 'research.'+study, 'base_package_hash': None, 'status': 'draft', 'production_ready': False,
                'gates': {k: False for k in ('syntax', 'references', 'semantics', 'golden_cases', 'source_verified', 'redistribution_reviewed')},
                'review_evidence': [], 'code_license': None, 'rules_license': None}
    write(out/'manifest.json', manifest)
    manifest['artifact_hash'] = artifact_hash(out)
    write(out/'manifest.json', manifest)
    load_package(out, ['drg.cc_mcc'])
    return {'source_rows': len(selected), 'compiled': len(rules), 'excluded': [r['id'] for r in excluded],
            'rules_by_phase': {p: sum(r['phase'] == p for r in rules) for p in ('mdc', 'adrg', 'drg')},
            'sets': len(sets), 'defaults': len(default_candidates), 'artifact_hash': manifest['artifact_hash'], 'production_ready': False}


def run_cases(package, cases, result_path):
    loaded = load_package(package, ['drg.cc_mcc'])
    results = []
    for item in cases:
        try:
            result = _group_loaded(loaded, item['case'], mode='research')
            results.append({'id': item['id'], 'result': result})
        except CaseInputError as error:
            # Invalid external case data must be visible; package/runtime errors are fatal.
            results.append({'id': item['id'], 'input_error': str(error)})
    Path(result_path).write_text(''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in results))
    return {'cases': len(results), 'input_errors': sum('input_error' in r for r in results)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    b = sub.add_parser('build'); b.add_argument('audit_rows', type=Path); b.add_argument('output', type=Path); b.add_argument('--all-mdc', action='store_true'); b.add_argument('--count-mode', choices=['unique_codes', 'occurrences'], default='unique_codes')
    r = sub.add_parser('run'); r.add_argument('package', type=Path); r.add_argument('cases', type=Path); r.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.command == 'build':
        rows = [json.loads(line) for line in args.audit_rows.open()]
        result = build(rows, args.output, full=args.all_mdc, count_mode=args.count_mode)
    else:
        result = run_cases(args.package, [json.loads(line) for line in args.cases.open()], args.output)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
