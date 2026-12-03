"""Offline JSON CLI for a validated OpenCHS package."""
import argparse, json
from load_package import group_package
from request_io import read_request_json
from runtime import MAX_TRACE_EVENTS

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('package'); ap.add_argument('case'); ap.add_argument('--fact-provider', action='append', default=[])
    ap.add_argument('--mode', choices=('production', 'research'), default='production')
    ap.add_argument('--context', help='JSON file containing region, care_setting and reference_date for production')
    ap.add_argument('--trace-limit', type=int, default=MAX_TRACE_EVENTS)
    args=ap.parse_args(); case=read_request_json(args.case, source='case')
    context=read_request_json(args.context, source='context') if args.context else None
    print(json.dumps(group_package(args.package, case, registered_fact_providers=args.fact_provider, mode=args.mode, context=context,
                                   trace_limit=args.trace_limit), ensure_ascii=False, sort_keys=True))
if __name__=='__main__': main()
