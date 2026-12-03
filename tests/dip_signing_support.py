"""Ephemeral test signing fixture; no private key is written to disk."""
from datetime import datetime, timedelta, timezone
import hashlib
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dip_release_registry import sign_registry


def signed_worker_env(directory, config):
    private = Ed25519PrivateKey.generate()
    public = private.public_key()
    now = datetime.now(timezone.utc)
    stamp = lambda value: value.strftime('%Y-%m-%dT%H:%M:%SZ')
    registry = {
        'format_version': 'dip-worker-test-release-1', 'registry_revision': 'test-release-1',
        'environment': 'test', 'system': 'DIP', 'status': 'test_active',
        'execution_mode': 'research', 'production_ready': False, 'independent_golden_cases': 0,
        'semantic_approval': {'status': 'test_approved'},
        'deployment_authorization': {'status': 'test_authorized'},
        'config': config, 'not_before': stamp(now - timedelta(minutes=1)),
        'expires_at': stamp(now + timedelta(hours=1)),
    }
    registry_file, public_file = directory / 'release.json', directory / 'public.pem'
    registry_file.write_text(json.dumps(sign_registry(registry, private, key_id='test-key')))
    public_file.write_bytes(public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    env = dict(config, DIP_TEST_REGISTRY_PATH=str(registry_file),
               DIP_TEST_PUBLIC_KEY_PATH=str(public_file), DIP_TEST_KEY_ID='test-key',
               DIP_TEST_PUBLIC_KEY_SHA256=hashlib.sha256(public.public_bytes(
                   serialization.Encoding.Raw, serialization.PublicFormat.Raw)).hexdigest(),
               DIP_TEST_REGISTRY_REVISION='test-release-1')
    return env, registry, private
