"""Partition non-executable ICD-11 hierarchy candidates into review batches."""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path


def partition(edges, *, max_batch=500, levels=('1', '2')):
    if not isinstance(max_batch, int) or max_batch < 1:
        raise ValueError('max_batch must be positive')
    groups = defaultdict(list)
    for edge in edges:
        if edge.get('status') != 'pending_business_review':
            raise ValueError('only pending edges can be partitioned')
        parent = edge.get('parent', '')
        match = re.match(r'^L(\d+)-', parent)
        level = match.group(1) if match else None
        if level in levels:
            groups[parent].append(edge)
    batches = []
    for parent in sorted(groups):
        values = sorted(groups[parent], key=lambda e: (e['child'], e['source_coordinates']))
        for offset in range(0, len(values), max_batch):
            chunk = values[offset:offset + max_batch]
            number = offset // max_batch + 1
            batches.append({
                'batch_id': f'{parent}-{number:03d}',
                'parent': parent,
                'level': re.match(r'^L(\d+)-', parent).group(1),
                'offset': offset,
                'count': len(chunk),
                'status': 'pending_business_review',
                'executable': False,
                'children': [edge['child'] for edge in chunk],
            })
    return {'artifact_kind': 'icd11_hierarchy_review_batches',
            'status': 'pending_business_review', 'production_ready': False,
            'max_batch': max_batch, 'levels': list(levels),
            'batch_count': len(batches), 'edge_count': sum(b['count'] for b in batches),
            'batches': batches}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('edges')
    parser.add_argument('output')
    parser.add_argument('--max-batch', type=int, default=500)
    args = parser.parse_args()
    edges = [json.loads(line) for line in Path(args.edges).read_text().splitlines() if line.strip()]
    report = partition(edges, max_batch=args.max_batch)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, sort_keys=True) + '\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'batches'}, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
