"""Explain unmatched representations; nearest arrays are candidates, never identity proofs."""
import argparse
import json
from collections import defaultdict
from pathlib import Path


def audit(rows, directory):
    sets, locations = defaultdict(set), defaultdict(list)
    for row in rows:
        if row['system'] == 'DRG' and row['source']['sheet'] == '集合' and row['kind'] == 'set_member':
            sets[row['raw']['A']].add(row['raw']['B'])
            locations[row['raw']['A']].append(row['source']['row'])
    arrays = [json.loads(l) for l in (directory/'code-arrays.jsonl').read_text().splitlines()]
    functions = [json.loads(l) for l in (directory/'functions.jsonl').read_text().splitlines()]
    tables = json.loads((directory/'exported-tables.json').read_text())
    # MDCZ stores category headers interleaved with diagnoses in one ordered array.
    trauma = next(f for f in functions if f['group'] == 'MDCZ' and f['kind'] == 'mdc')
    ref = trauma['control']['body']['body'][0]['declarations'][0]['init']['ref']
    flat = next(a for a in arrays if a['id'] == ref)
    categories = defaultdict(set)
    label = None
    for value in flat['values']:
        if value.endswith('创伤'):
            label = value
        elif label is None:
            raise ValueError('trauma code before category header')
        else:
            categories[label].add(value)
    exact = {frozenset(a['values']) for a in arrays}
    report = []
    for name, codes in sorted(sets.items()):
        if frozenset(codes) in exact:
            continue
        item = {'name': name, 'source_rows': locations[name], 'source_count': len(codes)}
        category_matches = [label for label, values in categories.items() if values == codes]
        if name.startswith('DI_Z') and category_matches:
            item.update(classification='exact_trauma_category', labels=category_matches, array_ref=ref, sources=flat['sources'])
        elif name.startswith('DI_Z'):
            label = max(categories, key=lambda key: len(codes & categories[key]))
            values = categories[label]
            item.update(classification='trauma_category_difference', label=label, array_ref=ref,
                        workbook_only=sorted(codes-values), reference_only=sorted(values-codes), sources=flat['sources'])
        elif name == 'OP_ALL':
            table = tables['SS_VALID']
            values = set(table['entries'])
            item.update(classification='exported_valid_operations', exact=values == codes,
                        workbook_only=sorted(codes-values), reference_only=sorted(values-codes))
        elif name in ('OP1_FL2', 'OP2_FL2'):
            union = sets['OP1_FL2'] | sets['OP2_FL2']
            matches = [a for a in arrays if set(a['values']) == union]
            if not matches:
                raise ValueError('FL2 union representation changed')
            item.update(classification='fl2_combined_union_not_equivalent_predicate',
                        array_refs=[a['id'] for a in matches],
                        note='Reference tests principal and secondary against union; source requires OP2 principal and OP1 present')
        else:
            # Restrict nearest candidates to those sharing at least one code; report all tied best matches.
            pool = [a for a in arrays if codes & set(a['values'])]
            if pool:
                distance = min(len(codes ^ set(a['values'])) for a in pool)
                candidates = [a for a in pool if len(codes ^ set(a['values'])) == distance]
            else:
                candidates = []
            item.update(classification='unresolved_member_difference' if candidates else 'no_overlapping_array', candidates=[])
            for a in candidates:
                owners = sorted({f['group'] for f in functions if f.get('group') and any(
                    f['source']['start'] <= loc['start'] < f['source']['end'] for loc in a['sources'])})
                item['candidates'].append({'ref': a['id'], 'owners': owners,
                    'workbook_only': sorted(codes-set(a['values'])), 'reference_only': sorted(set(a['values'])-codes),
                    'sources': a['sources']})
        report.append(item)
    return {'production_ready': False, 'unmatched': len(report), 'trauma_categories': len(categories),
            'items': report, 'warning': 'Nearest arrays are navigation hints; source data is never amended.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rows', type=Path); parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    result = audit([json.loads(l) for l in args.rows.open()], args.directory)
    (args.directory/'set-audit.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'items'}, ensure_ascii=False))
    for r in result['items']:
        print(r['name'], r['classification'], r.get('exact', ''), r.get('labels', ''),
              [(c['owners'], c['workbook_only'], c['reference_only']) for c in r.get('candidates', [])])
