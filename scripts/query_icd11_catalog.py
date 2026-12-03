"""Exact lookup in the approved Chinese catalog, not a clinical coding service."""
import argparse
import hashlib
import json

from artifact_hash import canonical_json
from bounded_json import bounded_json_loads
from build_icd11_dictionary_source import verify_catalog_approval
from dip_audit_io import regular_input

MAX_CATALOG_BYTES = 32 * 1024 * 1024
MAX_QUERY_CODES = 1000
CODE_SYSTEM = 'ICD-11-MMS-CN'


def read_catalog(path):
    with regular_input(path, MAX_CATALOG_BYTES) as stream:
        data = stream.read(MAX_CATALOG_BYTES + 1)
    if len(data) > MAX_CATALOG_BYTES:
        raise ValueError('catalog byte limit exceeded')
    return bounded_json_loads(data, source='ICD-11 catalog')


def prepare_catalog(catalog, *, code_system, version):
    """Validate identity once and return a private index for repeated lookups."""
    verify_catalog_approval(catalog)
    if catalog.get('code_system') != 'ICD-11-MMS':
        raise ValueError('unexpected catalog code system')
    expected_version = 'snapshot:' + catalog['source_sha256']
    if code_system != CODE_SYSTEM or version != expected_version:
        raise ValueError('catalog query system or version mismatch')
    return {row['code']: dict(row) for row in catalog['records'] if row.get('code')}


def query(catalog, codes, *, code_system, version):
    index = prepare_catalog(catalog, code_system=code_system, version=version)
    expected_version = 'snapshot:' + catalog['source_sha256']
    if (not isinstance(codes, list) or not 1 <= len(codes) <= MAX_QUERY_CODES or
            any(not isinstance(code, str) or not 1 <= len(code) <= 128 or
                any(char.isspace() for char in code) for code in codes)):
        raise ValueError('invalid catalog query codes')
    results = []
    for code in codes:
        row = index.get(code)
        result = {'code': code, 'status': 'not_in_catalog'}
        if row is not None:
            result.update(status='valid_code' if row['valid_code'] else 'non_coding_node',
                          name=row['name'], kind=row['kind'],
                          source_coordinates=row['source_coordinates'])
        results.append(result)
    return {'artifact_kind': 'icd11_catalog_lookup', 'production_ready': False,
            'code_system': CODE_SYSTEM, 'version': expected_version,
            'source_sha256': catalog['source_sha256'],
            'catalog_canonical_sha256': hashlib.sha256(canonical_json(catalog)).hexdigest(),
            'results': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('catalog')
    parser.add_argument('codes', nargs='+')
    parser.add_argument('--code-system', required=True)
    parser.add_argument('--version', required=True)
    args = parser.parse_args()
    report = query(read_catalog(args.catalog), args.codes,
                   code_system=args.code_system, version=args.version)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
