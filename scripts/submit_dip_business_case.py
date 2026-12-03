"""Submit an explicit NHSA-shaped DIP source case through the signed producer."""
import argparse
import asyncio
import json
from pathlib import Path
import sys


def load(path):
    with path.open('rb') as file:
        data = file.read(1048577)
    if len(data) > 1048576:
        raise ValueError('input size limit')
    return json.loads(data)


async def run(args):
    import nats
    from unicare_sdk.data.semantics.dip_shadow_submit import DIPShadowSubmitter
    env = load(args.worker_env)
    source = load(args.source)
    if env.get('DIP_SHADOW_OUTBOX_TENANT') != args.tenant:
        raise ValueError('tenant mismatch')
    producer = DIPShadowSubmitter(None, env)
    event = producer.prepare_business_case(request_id=args.request_id, source=source)
    nc = await nats.connect(env['NATS_URL'], user=env.get('NATS_USER', ''), password=env.get('NATS_PASSWORD', ''))
    try:
        producer.client = nc
        print(json.dumps(await producer.publish(event)))
    finally:
        await nc.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unicare', type=Path, required=True)
    parser.add_argument('--worker-env', type=Path, required=True)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--request-id', required=True)
    parser.add_argument('--tenant', required=True)
    parser.add_argument('--deps', action='append', default=[])
    args = parser.parse_args()
    sys.path[:0] = [str(args.unicare/'shared/sdk'), str(args.unicare), *args.deps]
    try:
        asyncio.run(run(args))
    except Exception as error:
        print(json.dumps({'status': 'not_confirmed', 'error_type': type(error).__name__}), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
