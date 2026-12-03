"""Submit an explicit canonical DIP case to the signed UniCareOS test worker.

Input JSON: request_id (canonical UUID), encounter_id, case. Reuse request_id
only to retry the same case/release. A queued receipt is not a grouping result.
Caller is responsible for source authorization and canonical field mapping.
"""
import argparse
import asyncio
import json
from pathlib import Path
import sys


def read_json(path):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    with path.open('rb') as file:
        raw = file.read(1048577)
    if len(raw) > 1048576:
        raise ValueError('input size limit')
    return json.loads(raw, object_pairs_hook=pairs)


async def submit(args):
    import nats
    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
    env, request = read_json(args.worker_env), read_json(args.request)
    if env.get('DIP_SHADOW_OUTBOX_TENANT') != args.tenant:
        raise ValueError('configured and requested tenants differ')
    if not isinstance(request, dict) or set(request) != {'request_id', 'encounter_id', 'case'}:
        raise ValueError('request fields mismatch')
    # Verify signature, input, bounds and tenant before any network connection.
    producer = DIPShadowSubmitter(None, env)
    event = producer.prepare(**request)
    nc = await nats.connect(env['NATS_URL'], user=env.get('NATS_USER', ''),
                            password=env.get('NATS_PASSWORD', ''))
    try:
        producer.client = nc
        print(json.dumps(await producer.publish(event)))
    finally:
        await nc.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unicare', type=Path, required=True)
    parser.add_argument('--worker-env', type=Path, required=True)
    parser.add_argument('--request', type=Path, required=True)
    parser.add_argument('--tenant', required=True)
    parser.add_argument('--deps', action='append', default=[])
    args = parser.parse_args()
    sys.path[:0] = [str(args.unicare/'shared/sdk'), str(args.unicare), *args.deps]
    try:
        asyncio.run(submit(args))
    except Exception as error:
        # No exception text: validation/transport errors may contain case data.
        print(json.dumps({'status': 'not_confirmed', 'error_type': type(error).__name__}), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
