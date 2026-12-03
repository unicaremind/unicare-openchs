"""Offline batch, package replay and external-expectation validation commands."""
import argparse
import json
import sys

from batch_runner import run_batch
from package_compare import compare_packages
from request_io import read_request_json
from validate_cases import validate_cases


def emit(value):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    for name in ('batch', 'compare', 'validate'):
        command = subparsers.add_parser(name)
        command.add_argument('package')
        if name == 'compare':
            command.add_argument('after_package')
            command.add_argument('--cases')
        else:
            command.add_argument('cases')
        command.add_argument('--mode', choices=('production', 'research'), default='production')
        command.add_argument('--context')
        command.add_argument('--fact-provider', action='append', default=[])
        if name == 'batch':
            command.add_argument('--trace-limit', type=int, default=100)
    args = parser.parse_args()
    try:
        context = read_request_json(args.context, source='context') if args.context else None
        options = {'mode': args.mode, 'context': context, 'registered_fact_providers': args.fact_provider}
        if args.command == 'batch':
            for record in run_batch(args.package, args.cases, trace_limit=args.trace_limit, **options):
                emit(record)
            return 1 if record['failed'] else 0
        if args.command == 'compare':
            report = compare_packages(args.package, args.after_package, args.cases, **options)
            emit(report)
            return 1 if report['replay'] and (report['replay']['changed'] or report['replay']['invalid']) else 0
        report = validate_cases(args.package, args.cases, **options)
        emit(report)
        counts = report['counts']
        # A pending-only or synthetic-only corpus cannot satisfy this command.
        return 0 if (counts['reviewed'] and not any(counts[key] for key in
                     ('invalid', 'pending', 'reviewed_failed', 'synthetic_failed'))) else 1
    except Exception:
        # Runtime failures remain failures, never converted to case rejections or groups.
        # Exceptions can contain case values; emit a fixed diagnostic on stderr.
        print('offline run aborted; output is incomplete; inspect locally without logging case data', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
