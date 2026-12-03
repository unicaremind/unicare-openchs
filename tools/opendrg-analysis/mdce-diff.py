"""Compare every MDCE synthetic case; expose exclusions and actual branch coverage."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


def read(path):
    with path.open() as stream:
        records = [json.loads(line) for line in stream]
    result = {r['id']: r for r in records}
    if len(result) != len(records):
        raise ValueError('duplicate ids: '+str(path))
    return result


def compare(directory, *, full=False, package=None):
    cases = read(directory/'cases.jsonl')
    actual = read(directory/'openchs-results.jsonl')
    reference = read(directory/'reference-results.jsonl')
    if cases.keys() != actual.keys() or cases.keys() != reference.keys():
        raise ValueError('case/result id mismatch')
    package = package or directory/'package'
    manifest = json.loads((package/'manifest.json').read_text())
    if any(r.get('result', {}).get('artifact_hash', manifest['artifact_hash']) != manifest['artifact_hash'] for r in actual.values()):
        raise ValueError('mixed OpenCHS package results')
    source_hashes = {r['source_sha256'] for r in reference.values()}
    if len(source_hashes) != 1:
        raise ValueError('mixed reference engines')
    rules = read(package/'rules.jsonl')
    reached = {t['rule_id'] for a in actual.values() for t in a.get('result', {}).get('trace', []) if t['matched'] is True}
    summary = {'cases': len(cases), 'production_ready': False, 'official_gold_standard': False,
               'package_artifact_hash': manifest['artifact_hash'], 'reference_sha256': sorted(source_hashes),
               'input_sha256': {name: hashlib.sha256((directory/name).read_bytes()).hexdigest()
                                for name in ('cases.jsonl', 'reference-results.jsonl', 'openchs-results.jsonl')},
               'coverage': {phase: {'compiled': sum(r['phase'] == phase for r in rules.values()),
                 'reached': sorted(r['action']['target'] for key, r in rules.items() if r['phase'] == phase and key in reached),
                 'unreached': sorted(r['action']['target'] for key, r in rules.items() if r['phase'] == phase and key not in reached)}
                for phase in ('mdc', 'adrg', 'drg')}, 'adapters': {},
               'limits': ['reference output is behavioral evidence, not independent clinical gold',
                          'difference classification compares normalized status/group only',
                          'case payloads in differences.jsonl are retained for local review']}
    observations = []
    for adapter in ('csv_result', 'secondary_facts_result'):
        counts, pairs = Counter(), Counter()
        for key, case in cases.items():
            a = actual[key].get('result', {})
            av = [a.get('status', 'input_error'), a.get('group') or a.get('details', {}).get('terminal_target')]
            ref = reference[key][adapter]
            if 'error' in ref:
                category, rv = 'reference_error', ref
            else:
                r = ref['value'][1]
                status = {'分组成功': 'grouped', '歧义病案': 'ambiguous', '未入组': 'ungrouped', '无法入组': 'ungrouped'}.get(r['status'])
                if status is None:
                    raise ValueError('unrecognized reference status: '+r['status'])
                rv = [status, r.get('drg') if status != 'ungrouped' else None]
                if case.get('comparison') == 'unrepresentable_or_invalid':
                    category = 'input_not_comparable'
                elif not full and r.get('mdc') != 'MDCE':
                    category = 'outside_mdce_scope'
                else:
                    category = 'match' if av == rv else 'difference'
            counts[category] += 1
            if category == 'difference':
                pairs[str(av)+' -> '+str(rv)] += 1
            if category != 'match':
                observations.append({'id': key, 'adapter': adapter, 'category': category,
                                     'openchs': av, 'reference': rv, 'case': case['case']})
        summary['adapters'][adapter] = {'counts': dict(counts), 'difference_pairs': dict(pairs)}
    (directory/'differences.jsonl').write_text(''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in observations))
    (directory/'differential-summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--all-mdc', action='store_true')
    parser.add_argument('--package', type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.directory, full=args.all_mdc, package=args.package), ensure_ascii=False, indent=2))
