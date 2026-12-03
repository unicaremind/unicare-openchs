"""Offline batch execution: pin a package snapshot and isolate invalid cases."""
from collections import Counter
import hashlib

from batch_io import read_records
from load_package import CaseInputError, _group_loaded, check_execution_mode, load_package
from runtime import check_trace_limit
from execution_identity import execution_identity


def prepare_package(path, providers, mode, context):
    loaded = load_package(path, providers)
    check_execution_mode(loaded, mode, context)
    if loaded['manifest']['system'] == 'DRG' and loaded['drg_plan'] is None:
        raise ValueError('DRG execution requires drg-execution-plan.json')
    return loaded


def run_batch(package, cases, *, mode='production', context=None,
              registered_fact_providers=(), trace_limit=100):
    """Stream row results followed by a completion summary; no summary on failure."""
    check_trace_limit(trace_limit)
    loaded = prepare_package(package, registered_fact_providers, mode, context)
    identity, digest = execution_identity(), hashlib.sha256()
    statuses, reasons, errors = Counter(), Counter(), Counter()
    total = 0
    for line, case, error in read_records(cases, digest=digest):
        total += 1
        if error is None:
            try:
                result = _group_loaded(loaded, case, mode=mode, context=context, trace_limit=trace_limit)
            except CaseInputError:
                error = 'CASE_INVALID'
        if error is not None:
            errors[error] += 1
            # Never echo the case, exception text, or user-supplied identifiers.
            yield {'type': 'case', 'line': line, 'error_code': error}
        else:
            statuses[result['status']] += 1
            reasons.update(result['reason_codes'])
            yield {'type': 'case', 'line': line, 'result': result}
    yield {'type': 'summary', 'complete': True, 'artifact_hash': loaded['artifact_hash'],
           'cases_sha256': digest.hexdigest(), 'execution_identity': identity,
           'execution_mode': mode, 'total': total, 'succeeded': sum(statuses.values()),
           'failed': sum(errors.values()), 'statuses': dict(sorted(statuses.items())),
           'reason_codes': dict(sorted(reasons.items())), 'errors': dict(sorted(errors.items()))}
