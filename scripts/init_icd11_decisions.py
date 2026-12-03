"""Create a pending ICD-11 hierarchy decision template from candidate edges."""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from dip_audit_output import write_jsonl


def init_decisions(edges, source_sha256, *, max_batch=500):
    if not isinstance(max_batch, int) or max_batch < 1:
        raise ValueError('max_batch must be positive')
    output = []
    seen = set()
    marker_parent = {e['child']: e['parent'] for e in edges
                     if e.get('basis') == 'ordered_marker_scope' and re.match(r'^L[1-5]-', e.get('parent', ''))}
    groups = defaultdict(list)
    for edge in edges:
        key = (edge['parent'], edge['child'], edge['source_coordinates'])
        if key in seen:
            raise ValueError('duplicate candidate edge')
        seen.add(key)
        review_parent = edge['parent'] if re.match(r'^L[1-5]-', edge['parent']) else marker_parent.get(edge['child'])
        match = re.match(r'^L[1-5]-(.+)$', review_parent or '')
        if not match:
            raise ValueError('candidate parent lacks review batch level: ' + edge['parent'])
        groups[review_parent].append(edge)
    for review_parent in sorted(groups):
        values = sorted(groups[review_parent], key=lambda e: (e['child'], e['source_coordinates']))
        for offset, edge in enumerate(values):
            batch_id = f'{review_parent}-{offset // max_batch + 1:03d}'
            output.append({
                'source_sha256': source_sha256,
                'batch_id': batch_id,
                'parent': edge['parent'], 'child': edge['child'],
                'source_coordinates': edge['source_coordinates'],
                'basis': edge.get('basis'), 'status': 'pending',
            })
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('edges'); parser.add_argument('source_sha256'); parser.add_argument('output')
    parser.add_argument('--max-batch', type=int, default=500)
    args = parser.parse_args()
    edges = [json.loads(line) for line in Path(args.edges).read_text().splitlines() if line.strip()]
    decisions = init_decisions(edges, args.source_sha256, max_batch=args.max_batch)
    write_jsonl(args.output, (json.dumps(item, ensure_ascii=False, sort_keys=True) for item in decisions))
    print(json.dumps({'pending': len(decisions), 'production_ready': False}, ensure_ascii=False))


if __name__ == '__main__': main()
