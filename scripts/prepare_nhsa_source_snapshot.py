"""Verify a source-owned snapshot and prepare an NHSA materialize request offline.

The expected hash must come from the source's delivery record. Hash verification
is integrity evidence, not authentication or a clinical/production approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID


MAX_BYTES = 16 * 1024 * 1024
SOURCE_FIELDS = {
    'encounter_id', 'diagnoses', 'procedures', 'diagnoses_complete',
    'procedures_complete', 'dictionary_systems', 'dictionary_versions',
    'source_revision',
}
SNAPSHOT_FIELDS = {
    'schema_version', 'provider_id', 'tenant_id', 'source_batch_id',
    'dip_request_id', 'groups', 'dip_source',
}


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate JSON key')
        value[key] = item
    return value


def _invalid_constant(value):
    raise ValueError('non-finite JSON number')


def _text(value, name):
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 255:
        raise ValueError(f'{name} must be explicit nonempty text')
    return value


def prepare(raw: bytes, *, expected_sha256: str, tenant_id: str, provider_id: str):
    """Bind exact source bytes to the existing NHSA API contract, without I/O."""
    if len(raw) > MAX_BYTES:
        raise ValueError('snapshot exceeds size limit')
    if not isinstance(expected_sha256, str) or not re.fullmatch('[0-9a-f]{64}', expected_sha256):
        raise ValueError('expected SHA-256 must be explicitly supplied')
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('source snapshot hash mismatch')
    snapshot = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)
    if not isinstance(snapshot, dict) or set(snapshot) != SNAPSHOT_FIELDS:
        raise ValueError('snapshot fields mismatch')
    if snapshot['schema_version'] != 'nhsa-dip-source-snapshot/v1':
        raise ValueError('unsupported snapshot schema')
    for name in ('provider_id', 'tenant_id', 'source_batch_id', 'dip_request_id'):
        _text(snapshot[name], name)
    if snapshot['tenant_id'] != _text(tenant_id, 'expected tenant'):
        raise ValueError('tenant mismatch')
    if snapshot['provider_id'] != _text(provider_id, 'expected provider'):
        raise ValueError('provider mismatch')
    request_id = snapshot['dip_request_id']
    if str(UUID(request_id)) != request_id or UUID(request_id).int == 0:
        raise ValueError('source must assign a nonzero canonical request UUID')
    groups = snapshot['groups']
    if not isinstance(groups, list) or not groups:
        raise ValueError('source must supply materialization groups')
    for group in groups:
        if not isinstance(group, dict) or set(group) != {'source_table', 'rows'}:
            raise ValueError('materialization group fields mismatch')
        _text(group['source_table'], 'source_table')
        if not isinstance(group['rows'], list) or not all(isinstance(row, dict) for row in group['rows']):
            raise ValueError('materialization rows must be objects')
    source = snapshot['dip_source']
    if not isinstance(source, dict) or set(source) != SOURCE_FIELDS:
        raise ValueError('source fields must be explicit; hash is bound to snapshot bytes')
    # Preserve the source's row-level coding identities. Never label ORM rows
    # with a dictionary version inferred from a query or deployment package.
    for kind in ('diagnoses', 'procedures'):
        if not isinstance(source[kind], list):
            raise ValueError('source rows must be lists')
        for row in source[kind]:
            if not isinstance(row, dict) or not set(row) <= {
                'code', 'coding_system', 'coding_version', 'is_primary', 'rank', 'performed_at',
            }:
                raise ValueError('source row fields mismatch')
    from unicare_sdk.data.semantics.dip_business_input import build_dip_case

    source = dict(source, source_content_hash=expected_sha256)
    build_dip_case(**source)
    request = {
        'source_batch_id': snapshot['source_batch_id'],
        'groups': groups,
        'dip_request_id': request_id,
        'dip_source': source,
    }
    receipt = {
        'schema_version': 'nhsa-dip-source-intake/v1',
        'status': 'prepared_offline',
        'tenant_id': tenant_id,
        'provider_id': provider_id,
        'source_batch_id': snapshot['source_batch_id'],
        'dip_request_id': request_id,
        'source_revision': source['source_revision'],
        'source_content_hash': expected_sha256,
        'request_sha256': hashlib.sha256(encode(request)).hexdigest(),
        'provider_authenticated': False,
        'source_completeness_independently_verified': False,
        'production_ready': False,
    }
    return request, receipt


def encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode('utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk-root', type=Path, required=True)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--tenant', required=True)
    parser.add_argument('--provider', required=True)
    parser.add_argument('--output', type=Path, required=True, help='New private output directory')
    args = parser.parse_args()
    sys.path.insert(0, str(args.sdk_root.resolve()))
    try:
        with args.snapshot.open('rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
        request, receipt = prepare(raw, expected_sha256=args.expected_sha256,
                                   tenant_id=args.tenant, provider_id=args.provider)
        args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
        for name, value in (('request.json', request), ('receipt.json', receipt)):
            with os.fdopen(os.open(args.output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
                stream.write(encode(value))
        print(json.dumps({'status': 'prepared_offline', 'production_ready': False}))
    except Exception as error:
        # Never emit source rows, tenant identifiers, paths or credentials.
        print(json.dumps({'status': 'blocked', 'error_type': type(error).__name__,
                          'production_ready': False}), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
