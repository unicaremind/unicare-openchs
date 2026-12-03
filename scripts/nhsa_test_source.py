"""Test-only signed source delivery and automatic NHSA HTTP producer.

Trust is injected by the test provisioner, never loaded from a delivery body.
Completeness is checked against a signed, closed test export inventory.
"""
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import json

from dip_release_registry import sign_registry, verify_registry
from prepare_nhsa_source_snapshot import MAX_BYTES, _object, _invalid_constant, encode, prepare


PROVIDER = 'synthetic-rehearsal-provider'
KEY_ID = 'nhsa-test-source-key'


def read_json(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError('source size limit')
    return json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def inventory(source):
    return {kind: {'count': len(source[kind]), 'sha256': digest(source[kind]),
                   'complete': source[kind + '_complete']}
            for kind in ('diagnoses', 'procedures')}


def issue(snapshot, private_key, *, now=None):
    """Provision a closed synthetic export; private key stays in process memory."""
    now = now or datetime.now(timezone.utc)
    raw = encode(snapshot)
    body, _ = prepare(raw, expected_sha256=hashlib.sha256(raw).hexdigest(),
                      tenant_id=snapshot['tenant_id'], provider_id=PROVIDER)
    if any(body['dip_source'][kind + '_complete'] is not True for kind in ('diagnoses', 'procedures')):
        raise ValueError('test export is not closed')
    manifest = {
        'schema_version': 'nhsa-test-source-delivery/v1', 'environment': 'test',
        'production_ready': False, 'provider_id': PROVIDER, 'tenant_id': snapshot['tenant_id'],
        'dip_request_id': body['dip_request_id'], 'source_batch_id': body['source_batch_id'],
        'source_revision': body['dip_source']['source_revision'],
        'snapshot_sha256': hashlib.sha256(raw).hexdigest(), 'request_sha256': digest(body),
        'inventory': inventory(body['dip_source']), 'export_closed': True,
        'not_before': (now - timedelta(seconds=5)).isoformat(),
        'expires_at': (now + timedelta(minutes=15)).isoformat(),
    }
    return raw, sign_registry(manifest, private_key, key_id=KEY_ID)


def authenticate(body, manifest, *, public_key, tenant, environment, now=None):
    if environment != 'test':
        raise ValueError('test source authentication is test-only')
    if not isinstance(manifest, dict) or not verify_registry(manifest, public_key):
        raise ValueError('untrusted source signature')
    if manifest['signature']['key_id'] != KEY_ID:
        raise ValueError('source signing key mismatch')
    if (manifest.get('schema_version') != 'nhsa-test-source-delivery/v1'
            or manifest.get('environment') != 'test' or manifest.get('production_ready') is not False
            or manifest.get('provider_id') != PROVIDER or manifest.get('tenant_id') != tenant):
        raise ValueError('source scope mismatch')
    now = now or datetime.now(timezone.utc)
    start = datetime.fromisoformat(manifest['not_before'])
    end = datetime.fromisoformat(manifest['expires_at'])
    if not start <= now < end or end - start > timedelta(minutes=16):
        raise ValueError('source delivery expired or invalid validity window')
    if digest(body) != manifest['request_sha256']:
        raise ValueError('request differs from signed source export')
    source = body['dip_source']
    if (body['dip_request_id'] != manifest['dip_request_id']
            or body['source_batch_id'] != manifest['source_batch_id']
            or source['source_revision'] != manifest['source_revision']
            or source['source_content_hash'] != manifest['snapshot_sha256']):
        raise ValueError('source identity mismatch')
    if (manifest.get('export_closed') is not True or inventory(source) != manifest['inventory']
            or any(source[kind + '_complete'] is not True for kind in ('diagnoses', 'procedures'))):
        raise ValueError('source inventory incomplete')


def verify_delivery(raw, manifest, *, public_key, tenant, environment):
    body, receipt = prepare(raw, expected_sha256=manifest['snapshot_sha256'],
                            tenant_id=tenant, provider_id=PROVIDER)
    authenticate(body, manifest, public_key=public_key, tenant=tenant, environment=environment)
    receipt.update(status='test_source_verified', environment='test',
                   provider_authenticated=True, source_completeness_verified_against_test_inventory=True,
                   manifest_sha256=digest(manifest))
    return body, receipt


def manifest_header(manifest):
    return base64.b64encode(encode(manifest)).decode('ascii')


def install_test_gate(app, *, public_key, tenant, environment):
    """Protect only the isolated test host, before the actual NHSA HTTP router."""
    if environment != 'test':
        raise ValueError('test gate cannot run outside test')
    from starlette.responses import JSONResponse

    @app.middleware('http')
    async def source_gate(request, call_next):
        if request.method == 'POST' and request.url.path == '/api/v1/data/nhsa/materialize':
            try:
                header = request.headers.get('x-nhsa-test-source', '')
                if len(header) > 16384 or request.headers.get('x-tenant-id') != tenant:
                    raise ValueError('scope mismatch')
                manifest = read_json(base64.b64decode(header, validate=True))
                raw = bytearray()
                async for chunk in request.stream():
                    raw.extend(chunk)
                    if len(raw) > MAX_BYTES:
                        raise ValueError('request size limit')
                # Cache for downstream FastAPI body parsing after stream consumption.
                request._body = bytes(raw)
                authenticate(read_json(raw), manifest, public_key=public_key,
                             tenant=tenant, environment=environment)
            except Exception:
                return JSONResponse({'detail': 'test source authentication failed'}, status_code=401)
        return await call_next(request)


async def deliver(directory, scenario, *, http, endpoint, public_key, tenant, environment):
    """Automatically consume a persisted signed delivery and invoke the real API."""
    with (directory/f'{scenario}-source-snapshot.json').open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    with (directory/f'{scenario}-source-manifest.json').open('rb') as stream:
        manifest = read_json(stream.read(MAX_BYTES + 1))
    body, receipt = verify_delivery(raw, manifest, public_key=public_key,
                                    tenant=tenant, environment=environment)
    response = await http.post(endpoint, json=body, headers={
        'x-tenant-id': tenant, 'x-correlation-id': body['dip_request_id'],
        'x-nhsa-test-source': manifest_header(manifest)})
    response.raise_for_status()
    receipt.update(status='test_source_submitted', command_id=response.json()['command_id'])
    return body, receipt, response.json()
