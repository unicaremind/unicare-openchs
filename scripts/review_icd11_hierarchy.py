"""Generate non-executable ICD-11 hierarchy candidates for human review."""
import argparse
import hashlib
import json
from pathlib import Path

from dip_audit_output import write_jsonl, write_text


def propose(catalog):
    records = catalog.get('records')
    if not isinstance(records, list):
        raise ValueError('catalog records are required')
    known = {r['code'] for r in records if r.get('code')}
    stack = []
    edges = []
    for record in records:
        code = record.get('code')
        kind = record.get('kind')
        if kind == 'chapter':
            stack = []
            continue
        if kind == 'level_marker':
            level = int(code[1:code.index('-')])
            stack = [item for item in stack if item[0] < level]
            if stack:
                edges.append(_edge(stack[-1][1], code, record, 'ordered_level_marker'))
            stack.append((level, code))
            continue
        if kind != 'code' or not code:
            continue
        if stack:
            edges.append(_edge(stack[-1][1], code, record, 'ordered_marker_scope'))
        if '.' in code:
            base = code.split('.', 1)[0]
            if base in known:
                edges.append(_edge(base, code, record, 'dotted_base_candidate'))
    unique = {(e['parent'], e['child'], e['source_coordinates'], e['basis']): e for e in edges}
    edges = list(unique.values())
    return {
        'artifact_kind': 'icd11_hierarchy_review',
        'status': 'pending_business_review',
        'production_ready': False,
        'source_sha256': catalog.get('source_sha256'),
        'catalog_sha256': hashlib.sha256(
            json.dumps(catalog, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
        ).hexdigest(),
        'executable': False,
        'edge_count': len(edges),
        'basis_counts': _counts(edges),
        'edges': edges,
    }


def _edge(parent, child, record, basis):
    return {'parent': parent, 'child': child,
            'source_coordinates': record['source_coordinates'],
            'basis': basis, 'status': 'pending_business_review'}


def _counts(edges):
    counts = {}
    for edge in edges:
        counts[edge['basis']] = counts.get(edge['basis'], 0) + 1
    return counts


def write_review(catalog_path, report_path, edges_path):
    catalog = json.loads(Path(catalog_path).read_text())
    report = propose(catalog)
    edges = report.pop('edges')
    write_jsonl(edges_path, (json.dumps(edge, ensure_ascii=False, sort_keys=True) for edge in edges))
    write_text(report_path, json.dumps(report, ensure_ascii=False, sort_keys=True) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('catalog')
    parser.add_argument('report')
    parser.add_argument('edges')
    args = parser.parse_args()
    print(json.dumps(write_review(args.catalog, args.report, args.edges), ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
