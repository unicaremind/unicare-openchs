"""Materialize owner-approved ICD-11 candidate edges as an explicit source snapshot."""
import argparse
import hashlib
import json
from pathlib import Path

from dip_audit_output import write_text
from artifact_hash import canonical_json

APPROVAL_PATH = Path(__file__).resolve().parents[1] / 'docs/rule-analysis/approval-record.json'
APPROVAL_SCOPE = 'ICD-11-MMS-CN owner-approved snapshot materialization'


def verify_catalog_approval(catalog):
    """Check catalog content against the repository's owner confirmation."""
    approval = json.loads(APPROVAL_PATH.read_text())
    matches = [item for item in approval.get('policy_confirmations', [])
               if item.get('scope') == APPROVAL_SCOPE]
    if len(matches) != 1:
        raise ValueError('missing or ambiguous ICD-11 policy approval')
    binding = matches[0].get('content_binding', {})
    actual = {
        'workbook_sha256': catalog.get('source_sha256'),
        'catalog_canonical_sha256': hashlib.sha256(canonical_json(catalog)).hexdigest(),
    }
    if any(binding.get(key) != value for key, value in actual.items()):
        raise ValueError('ICD-11 policy approval content binding mismatch')
    return binding


def verify_approval(catalog, edges):
    """Bind policy to complete content; the repository record is not a signature."""
    binding = verify_catalog_approval(catalog)
    if binding.get('edges_canonical_sha256') != hashlib.sha256(canonical_json(edges)).hexdigest():
        raise ValueError('ICD-11 policy approval content binding mismatch')


def build(catalog, edges):
    verify_approval(catalog, edges)
    if catalog.get('code_system') != 'ICD-11-MMS':
        raise ValueError('unexpected ICD-11 code system')
    source_sha256 = catalog.get('source_sha256')
    if not isinstance(source_sha256, str) or len(source_sha256) != 64:
        raise ValueError('catalog source hash is required')
    records = {r['code']: r for r in catalog.get('records', []) if r.get('code')
               and r.get('kind') in ('code', 'level_marker')}
    parents = {code: [] for code in records}
    coordinates = {code: [record['source_coordinates']] for code, record in records.items()}
    seen = set()
    for edge in edges:
        if edge.get('status') != 'pending_business_review':
            raise ValueError('candidate edges must be pending before owner policy materialization')
        parent, child = edge.get('parent'), edge.get('child')
        if parent not in records or child not in records:
            raise ValueError('candidate edge references an unknown catalog code')
        pair = (parent, child)
        if pair in seen:
            raise ValueError('duplicate candidate edge')
        seen.add(pair)
        parents[child].append(parent)
        coordinates[child].append(edge['source_coordinates'])
    nodes = []
    for code in sorted(records):
        nodes.append({'code': code, 'parents': sorted(set(parents[code])),
                      'source_coordinates': sorted(set(coordinates[code]))})
    source = {'format_version': '1.0', 'dictionaries': {'diagnosis': {
        'code_system': 'ICD-11-MMS-CN',
        'version': 'snapshot:' + source_sha256,
        'provenance': {
            'publisher': 'Project owner confirmed official ICD-11 Chinese workbook',
            'release': 'owner-approved snapshot:' + source_sha256,
            'license': 'owner-confirmed source; redistribution terms pending explicit text',
            'upstream_sha256': source_sha256,
        },
        'nodes': nodes,
    }}}
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('catalog'); parser.add_argument('edges'); parser.add_argument('output')
    args = parser.parse_args()
    catalog = json.loads(Path(args.catalog).read_text())
    edges = [json.loads(line) for line in Path(args.edges).read_text().splitlines() if line.strip()]
    source = build(catalog, edges)
    write_text(args.output, json.dumps(source, ensure_ascii=False, sort_keys=True) + '\n', limit=32 * 1024 * 1024)
    print(json.dumps({'nodes': len(source['dictionaries']['diagnosis']['nodes']),
                      'edges': sum(len(n['parents']) for n in source['dictionaries']['diagnosis']['nodes']),
                      'source_sha256': catalog['source_sha256']}, ensure_ascii=False))


if __name__ == '__main__': main()
