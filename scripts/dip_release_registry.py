"""Ed25519-signed DIP release registry primitives.

Signing is deliberately separate from package compilation. A registry is
production-eligible only when an authorized release process signs it and all
semantic/deployment gates are explicitly true.
"""
from __future__ import annotations

import base64
import argparse
import json
from pathlib import Path
from typing import Any
from copy import deepcopy

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def canonical_registry(value: dict[str, Any]) -> bytes:
    unsigned = {key: item for key, item in value.items() if key != 'signature'}
    return json.dumps(unsigned, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')


def load_private_key(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError('registry key must be Ed25519')
    return key


def sign_registry(registry: dict[str, Any], private_key: Ed25519PrivateKey,
                  *, key_id: str) -> dict[str, Any]:
    if not isinstance(key_id, str) or not key_id.strip():
        raise ValueError('key_id is required')
    result = deepcopy(registry)
    result['signature'] = {
        'scheme': 'Ed25519',
        'key_id': key_id,
        'value': base64.b64encode(private_key.sign(canonical_registry(result))).decode('ascii'),
    }
    return result


def verify_registry(registry: dict[str, Any], public_key: Ed25519PublicKey) -> bool:
    signature = registry.get('signature')
    if (not isinstance(signature, dict) or signature.get('scheme') != 'Ed25519'
            or not isinstance(signature.get('key_id'), str)
            or not isinstance(signature.get('value'), str)):
        return False
    try:
        public_key.verify(base64.b64decode(signature['value'], validate=True), canonical_registry(registry))
    except Exception:
        return False
    return True


def production_gate(registry: dict[str, Any], *, signature_valid: bool) -> list[str]:
    blockers = []
    if registry.get('environment') == 'test':
        blockers.append('test registry cannot authorize production')
    if not signature_valid:
        blockers.append('registry signature is not trusted')
    if registry.get('status') != 'active':
        blockers.append('registry is not active')
    if registry.get('production_ready') is not True:
        blockers.append('registry production_ready is not true')
    if registry.get('semantic_approval', {}).get('status') != 'approved':
        blockers.append('semantic approval is not approved')
    if registry.get('deployment_authorization', {}).get('status') != 'authorized':
        blockers.append('deployment authorization is not authorized')
    if not isinstance(registry.get('independent_golden_cases'), int) or registry['independent_golden_cases'] < 1:
        blockers.append('independent golden cases are missing')
    return blockers


def test_release_gate(registry, *, trusted_keys, artifact_hash, package_revision):
    """Verify against an externally supplied test trust store, never a body key."""
    signature = registry.get('signature') or {}
    key = trusted_keys.get(signature.get('key_id'))
    if key is None or not verify_registry(registry, key):
        return ['test registry signature is not trusted']
    if (registry.get('environment') != 'test' or registry.get('system') != 'DIP'
            or registry.get('production_ready') is not False
            or registry.get('status') != 'test_active'
            or registry.get('artifact_hash') != artifact_hash
            or registry.get('package_revision') != package_revision
            or registry.get('execution_mode') != 'research'
            or registry.get('semantic_approval') != {'status': 'test_approved'}
            or registry.get('deployment_authorization') != {'status': 'test_authorized'}):
        return ['test registry scope or package mismatch']
    return []


__all__ = ['canonical_registry', 'load_private_key', 'sign_registry', 'verify_registry', 'production_gate']


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    sign = sub.add_parser('sign')
    sign.add_argument('registry', type=Path)
    sign.add_argument('private_key', type=Path)
    sign.add_argument('--key-id', required=True)
    args = parser.parse_args()
    if args.command == 'sign':
        registry = json.loads(args.registry.read_text(encoding='utf-8'))
        signed = sign_registry(registry, load_private_key(args.private_key), key_id=args.key_id)
        args.registry.write_text(json.dumps(signed, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({'registry': str(args.registry), 'key_id': args.key_id}, ensure_ascii=False))


if __name__ == '__main__':
    main()
