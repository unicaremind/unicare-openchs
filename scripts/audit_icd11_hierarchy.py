"""Audit candidate ICD-11 edges without treating them as executable hierarchy."""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path


def audit(catalog, edges):
    known = {r.get('code') for r in catalog.get('records', []) if r.get('code')}
    pairs = set()
    children = defaultdict(set)
    parents = defaultdict(set)
    for edge in edges:
        if edge.get('status') != 'pending_business_review' or not edge.get('source_coordinates'):
            raise ValueError('candidate edge is not pending or lacks source coordinates')
        parent, child = edge.get('parent'), edge.get('child')
        if not isinstance(parent, str) or not isinstance(child, str) or parent not in known or child not in known:
            raise ValueError('candidate edge references an unknown code')
        pair = (parent, child)
        if pair in pairs:
            raise ValueError('duplicate candidate hierarchy edge')
        pairs.add(pair)
        children[parent].add(child)
        parents[child].add(parent)
    nodes = set(children) | set(parents)
    indegree = {node: len(parents[node]) for node in nodes}
    queue = [node for node, degree in indegree.items() if degree == 0]
    visited = 0
    while queue:
        node = queue.pop()
        visited += 1
        for child in children[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)
    if visited != len(nodes):
        raise ValueError('candidate hierarchy contains a cycle')
    multi_parent_basis = defaultdict(int)
    multi_parent_levels = defaultdict(int)
    multi_parent_depths = defaultdict(int)
    by_child = defaultdict(list)
    for edge in edges:
        by_child[edge['child']].append(edge)
    for child_edges in by_child.values():
        if len(child_edges) > 1:
            multi_parent_basis['+'.join(sorted(edge['basis'] for edge in child_edges))] += 1
            marker = next((edge['parent'] for edge in child_edges if edge['basis'] == 'ordered_marker_scope'), '')
            match = re.match(r'^L(\d+)-', marker)
            if match:
                multi_parent_levels[match.group(1)] += 1
            child = child_edges[0]['child']
            if '.' in child:
                multi_parent_depths[str(child.count('.') + 1)] += 1
    return {
        'artifact_kind': 'icd11_hierarchy_structure_audit',
        'status': 'pending_business_review',
        'production_ready': False,
        'executable': False,
        'source_sha256': catalog.get('source_sha256'),
        'edge_count': len(pairs),
        'node_count': len(nodes),
        'multi_parent_node_count': sum(len(value) > 1 for value in parents.values()),
        'max_parent_count': max((len(value) for value in parents.values()), default=0),
        'multi_parent_basis_counts': dict(sorted(multi_parent_basis.items())),
        'multi_parent_level_counts': dict(sorted(multi_parent_levels.items())),
        'multi_parent_depth_counts': dict(sorted(multi_parent_depths.items())),
        'acyclic': True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('catalog')
    parser.add_argument('edges')
    parser.add_argument('report')
    args = parser.parse_args()
    catalog = json.loads(Path(args.catalog).read_text())
    edges = [json.loads(line) for line in Path(args.edges).read_text().splitlines() if line.strip()]
    report = audit(catalog, edges)
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, sort_keys=True) + '\n')
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
