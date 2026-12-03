"""Compare extracted OpenDRG facts with OpenCHS source audit, without executing either engine."""
import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path


def compare(rows, tables, arrays, flow):
    def exclusion(value):
        # A comparison convention only; it does not amend source data or approve policy.
        return None if value in ('无', '999') else value.removeprefix('EX_')

    cc = {r['raw']['A']: (r['raw']['D'], exclusion(r['raw']['C'])) for r in rows
          if r['source']['sheet'] == 'CC' and r['kind'] == 'cc_entry'}
    engine_cc = {code: (category, exclusion(ref)) for category in ('CC', 'MCC')
                 for code, ref in tables[category]['entries']}
    exclusions = defaultdict(set)
    for row in rows:
        if row['source']['sheet'] == '排除表' and row['kind'] == 'set_member':
            exclusions[row['raw']['B']].add(exclusion(row['raw']['A']))
    engine_exclusions = defaultdict(set)
    for code, ref in tables['CCE']['entries']:
        engine_exclusions[code].add(exclusion(ref))

    def differences(left, right):
        return [{'code': code, 'workbook': sorted(left[code]) if isinstance(left.get(code), set) else left.get(code),
                 'opendrg': sorted(right[code]) if isinstance(right.get(code), set) else right.get(code)}
                for code in sorted(left.keys() | right.keys()) if left.get(code) != right.get(code)]

    source_sets = defaultdict(set)
    for row in rows:
        if row['system'] == 'DRG' and row['source']['sheet'] == '集合' and row['kind'] == 'set_member':
            source_sets[row['raw']['A']].add(row['raw']['B'])
    array_sets = {frozenset(a['values']) for a in arrays}
    matches = sorted(name for name, codes in source_sets.items() if frozenset(codes) in array_sets)
    groups = {r['raw']['A'] for r in rows if r['source']['sheet'] == 'DRG' and r['kind'] == 'rule'}
    returned = set(flow['returned_targets'])
    return {
        'production_ready': False,
        'normalization_for_comparison': {'EX_prefix': 'strip EX_ from workbook identifiers',
                                         'no_exclusion': 'compare workbook 无 and engine 999 as null; source retained'},
        'cc': {'workbook': len(cc), 'opendrg': len(engine_cc), 'differences': differences(cc, engine_cc)},
        'exclusions': {'workbook_codes': len(exclusions), 'opendrg_codes': len(engine_exclusions),
                       'workbook_multi_table_codes': sum(len(v) > 1 for v in exclusions.values()),
                       'differences': differences(exclusions, engine_exclusions)},
        'code_sets': {'workbook_named_sets': len(source_sets), 'exact_member_matches': len(matches),
                      'matched_names': matches, 'note': 'Membership equality ignores ordering; unmatched is not necessarily missing logic'},
        'outputs': {'workbook_groups': len(groups), 'literal_return_targets': len(returned),
                    'not_literal_returned': sorted(groups-returned), 'not_in_workbook': sorted(returned-groups),
                    'note': 'Static literals do not establish path reachability, official correctness, or coverage of dynamic targets'},
        'mdc_call_order': [c['group'] for c in flow['mdc_calls']],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('audit_rows', type=Path)
    parser.add_argument('analysis_dir', type=Path)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.audit_rows.open()]
    out = args.analysis_dir
    report = compare(rows, json.loads((out/'exported-tables.json').read_text()),
                     [json.loads(line) for line in (out/'code-arrays.jsonl').open()],
                     json.loads((out/'decision-flow.json').read_text()))
    summary = json.loads((out/'summary.json').read_text())
    report['engine_sha256'] = summary['selected_engine']['sha256']
    report['audit_rows_sha256'] = hashlib.sha256(args.audit_rows.read_bytes()).hexdigest()
    report['workbook_sha256'] = sorted({r['source']['sha256'] for r in rows if r['system'] == 'DRG'})
    (out/'workbook-comparison.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({k: v for k, v in report.items() if k not in ('code_sets',)}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
