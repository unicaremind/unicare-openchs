"""Reproduce structural evidence for the design; never infer grouping semantics."""
import collections
import hashlib
import json
from pathlib import Path
from workbook_publication import publication_guard

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'docs/rule-analysis'


def main():
    with publication_guard(DATA):
        return _main()


def _main():
    inventory = json.loads((DATA / 'inventory.json').read_text(encoding='utf-8'))
    sources = {w['file']: w['sha256'] for w in inventory}
    for name, expected in sources.items():
        if hashlib.sha256((ROOT / 'docs' / name).read_bytes()).hexdigest() != expected:
            raise ValueError('Source changed; rerun inspect_workbooks.py and audit_rules.py')
    sets = collections.defaultdict(set)
    exclusions = set()
    cc = collections.Counter()
    blanks = collections.Counter()
    children = collections.defaultdict(list)
    dip_core = collections.Counter()
    actions = collections.Counter()
    mixed = []
    blank_adrgs = []
    rows_seen = collections.Counter()
    ids = set()
    audit_path = DATA / 'audit/rows.jsonl'
    with audit_path.open(encoding='utf-8') as stream:
        for line in stream:
            r = json.loads(line)
            source, v = r['source'], r['raw']
            if source['sha256'] != sources.get(source['workbook']):
                raise ValueError('Audit source hash mismatch')
            key = (source['workbook'], source['sheet'], source['row'])
            if key in ids:
                raise ValueError('Duplicate source row: ' + str(key))
            ids.add(key)
            rows_seen[key[:2]] += 1
            sheet = source['sheet']
            if r['kind'] == 'set_member' and sheet == '集合':
                sets[v['D']].add(v['A'])
            if r['kind'] == 'set_member' and sheet == '排除表':
                exclusions.add(v['A'])
            if r['kind'] == 'cc_entry':
                cc[v['D']] += 1
            if r['system'] == 'DRG' and r['kind'] == 'rule':
                if r['syntax_status'] == 'empty':
                    blanks[sheet] += 1
                    if sheet == 'ADRG':
                        blank_adrgs.append({'code': v['A'], 'parent': v['D'], 'source': source})
                if sheet == 'DRG':
                    children[v['D']].append({
                        'code': v['A'], 'priority': int(v['F']),
                        'empty': r['syntax_status'] == 'empty', 'row': source['row']})
            if r['system'] == 'DIP' and r['kind'] == 'rule' and sheet != '六、基层病种':
                dip_core[v['A']] += 1
            if sheet == '五、不纳入分组的主要手术操作' and r['kind'] == 'eligibility_rule':
                actions[r['components']['C']['action']] += 1
            for d in r['diagnostics']:
                if d['code'] == 'E_MIXED_PRECEDENCE':
                    mixed.append({'source': source, 'cell': d['cell'], 'expression': v['G']})
    expected_rows = {(w['file'], s['name']): s['nonempty_rows']
                     for w in inventory for s in w['sheets']}
    if dict(rows_seen) != expected_rows:
        raise ValueError('Audit rows do not reconcile with inventory')
    histogram = collections.Counter(len(c) for c in children.values())
    report = {
        'profile_version': '0.1.0',
        'basis': 'regenerated source-row audit; structural evidence only',
        'sources': sources,
        'audit_rows_sha256': hashlib.sha256(audit_path.read_bytes()).hexdigest(),
        'source_rows': len(ids),
        'drg': {
            'sets_by_type': {k: len(v) for k, v in sorted(sets.items())},
            'exclusion_sets': len(exclusions), 'cc_entries_by_type': dict(sorted(cc.items())),
            'empty_rules_by_level': dict(sorted(blanks.items())),
            'adrg_child_count_histogram': {str(k): v for k, v in sorted(histogram.items())},
            'single_child_empty': sum(len(c) == 1 and c[0]['empty'] for c in children.values()),
            'multiple_children_with_empty': sum(len(c) > 1 and any(x['empty'] for x in c)
                                                for c in children.values()),
            'every_parent_has_exactly_one_empty_child': all(
                sum(x['empty'] for x in c) == 1 for c in children.values()),
            'every_empty_child_is_last_by_source_priority': all(
                max(c, key=lambda x: x['priority'])['empty'] for c in children.values()),
            'blank_adrgs': blank_adrgs,
        },
        'dip': {'core_rows_by_category': dict(sorted(dip_core.items())),
                'core_rows_total': sum(dip_core.values()),
                'procedure_actions': dict(sorted(actions.items())),
                'mixed_precedence': mixed},
    }
    target = DATA / 'structural-profile.json'
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'source_rows': len(ids), 'adrg_parents': len(children),
                      'dip_core_rows': sum(dip_core.values()), 'mixed_expressions': len(mixed)},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
