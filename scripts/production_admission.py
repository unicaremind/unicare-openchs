"""Check detached evidence against an execution snapshot, without issuing approval."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date

from artifact_hash import canonical_json
from bounded_json import JSONBudget, bounded_json_loads
from batch_io import MAX_BATCH_ROWS, MAX_LINE_BYTES
from execution_identity import execution_identity
from load_package import load_package, _group_loaded
from package_io import read_package_files

EVIDENCE_FILES = {'verification.json', 'golden-cases.jsonl', 'validation-report.json'}


def check_production_admission(package_dir, registered_fact_providers=(), *, evidence_dir=None):
    return check_loaded_admission(load_package(package_dir, registered_fact_providers), evidence_dir=evidence_dir)


def check_loaded_admission(loaded, *, evidence_dir=None):
    """Read evidence once; never reload or mutate the executor's package."""
    manifest = loaded['manifest']
    blockers = []
    replay = {'complete': False, 'passed': 0, 'failed': 0, 'errors': 0}
    if manifest['status'] != 'verified' or manifest['production_ready'] is not True:
        blockers.append('package is not verified production-ready')
    if loaded['profile']['status'] != 'verified':
        blockers.append('semantic profile is not verified')
    if evidence_dir is None:
        blockers.append('detached evidence directory is required')
    else:
        try:
            records = _check_evidence(loaded, read_package_files(evidence_dir))
            replay = _replay(loaded, records)
            if replay['failed'] or replay['errors']:
                blockers.append('evidence replay did not pass')
        except (ValueError, OSError):
            # Evidence may contain clinical inputs: do not echo parser errors.
            blockers.append('detached evidence is invalid or inconsistent')
    consistent = not blockers
    # No trusted approval verifier exists yet. Rehashing a bundle or supplying
    # a reviewer name must never authorize production.
    blockers.append('trusted release approval is not implemented')
    return {'admitted': False, 'evidence_consistent': consistent,
            'replay': replay,
            'evidence_authenticity_verified': False,
            'system': manifest['system'], 'package_revision': manifest['package_revision'],
            'artifact_hash': loaded['artifact_hash'], 'blockers': blockers}


def _check_evidence(loaded, files):
    from validate_cases import VALIDATOR

    if set(files) != EVIDENCE_FILES:
        raise ValueError('evidence files')
    budget = JSONBudget(max_tokens=500_000)
    approval = bounded_json_loads(files['verification.json'], source='verification', budget=budget)
    report = bounded_json_loads(files['validation-report.json'], source='report', budget=budget)
    if not isinstance(approval, dict) or not isinstance(report, dict):
        raise ValueError('evidence envelope')
    expected_fields = {'status', 'system', 'package_revision', 'artifact_hash',
                       'independent_golden_cases', 'reviewer_ids', 'approved_at',
                       'golden_cases_sha256', 'verification_sha256'}
    if set(approval) != expected_fields:
        raise ValueError('approval fields')
    manifest = loaded['manifest']
    if (approval['status'] != 'approved' or approval['system'] != manifest['system']
            or approval['package_revision'] != manifest['package_revision']
            or approval['artifact_hash'] != loaded['artifact_hash']):
        raise ValueError('approval binding')
    reviewers = approval['reviewer_ids']
    if (not isinstance(reviewers, list) or not reviewers
            or any(type(v) is not str or not v.strip() or v.strip() != v for v in reviewers)
            or len(set(reviewers)) != len(reviewers)):
        raise ValueError('reviewer declarations')
    approved = approval['approved_at']
    if type(approved) is not str or date.fromisoformat(approved).isoformat() != approved:
        raise ValueError('approval date')
    for field, filename in [('golden_cases_sha256', 'golden-cases.jsonl'),
                            ('verification_sha256', 'validation-report.json')]:
        if approval[field] != hashlib.sha256(files[filename]).hexdigest():
            raise ValueError('evidence digest')
    if (report.get('complete') is not True or report.get('artifact_hash') != loaded['artifact_hash']
            or report.get('cases_sha256') != approval['golden_cases_sha256']
            or report.get('execution_mode') != 'research'
            or report.get('execution_identity') != execution_identity()
            or report.get('release_authorized') is not False
            or report.get('evidence_authenticity_verified') is not False):
        raise ValueError('report binding')
    lines, seen, records = [], set(), []
    # Preserve physical lines just as validate_cases/read_records do.
    for number, raw in enumerate(files['golden-cases.jsonl'].split(b'\n'), 1):
        if len(raw) + 1 > MAX_LINE_BYTES:
            raise ValueError('case line limit')
        if not raw.strip():
            continue
        if len(lines) >= MAX_BATCH_ROWS:
            raise ValueError('case row limit')
        record = bounded_json_loads(raw, source='case', budget=budget)
        if next(VALIDATOR.iter_errors(record), None) is not None:
            raise ValueError('case schema')
        if (record['review_status'] != 'reviewed' or record['reviewer'] not in reviewers
                or record['artifact_hash'] != loaded['artifact_hash']
                or record['code_dictionary_systems'] != manifest['code_dictionary_systems']
                or record['code_dictionary_versions'] != manifest['code_dictionary_versions']
                or record['expected']['system'] != manifest['system']):
            raise ValueError('case binding or provenance')
        digest = hashlib.sha256(canonical_json(record['case'])).hexdigest()
        if digest in seen:
            raise ValueError('duplicate case')
        seen.add(digest)
        lines.append(number)
        records.append(record)
    count = approval['independent_golden_cases']
    if type(count) is not int or count < 1 or count != len(lines):
        raise ValueError('independent count')
    counts = {'total': count, 'reviewed': count, 'reviewed_passed': count,
              'pending': 0, 'invalid': 0, 'synthetic': 0, 'reviewed_failed': 0,
              'synthetic_passed': 0, 'synthetic_failed': 0}
    if (report.get('counts') != counts
            or any(type(v) is not int for v in report['counts'].values())
            or type(report.get('reviewed_pass_rate')) not in (int, float)
            or report['reviewed_pass_rate'] != 1):
        raise ValueError('report counts')
    results = report.get('records')
    if not isinstance(results, list) or len(results) != count:
        raise ValueError('report rows')
    for number, result in zip(lines, results):
        if (not isinstance(result, dict) or type(result.get('line')) is not int
                or result != {'line': number, 'classification': 'reviewed',
                              'passed': True, 'mismatched_fields': []}
                or result['passed'] is not True):
            raise ValueError('report outcome')
    return records


def _replay(loaded, records):
    """Replay the validated in-memory evidence, never reread case files."""
    summary = {'complete': True, 'passed': 0, 'failed': 0, 'errors': 0}
    for record in records:
        try:
            result = _group_loaded(loaded, record['case'], mode='research', trace_limit=0)
            actual = {key: result[key] for key in ('system', 'status', 'group', 'reason_codes')}
            actual.update({key: result['details'][key] for key in ('candidates', 'missing_paths')})
            matches = all(sorted(actual[key]) == sorted(expected) if isinstance(expected, list)
                          else actual[key] == expected for key, expected in record['expected'].items())
        except Exception:
            # Neither exception text nor clinical values belong in admission output.
            summary['errors'] += 1
            continue
        summary['passed' if matches else 'failed'] += 1
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('package')
    parser.add_argument('--evidence-dir')
    parser.add_argument('--fact-provider', action='append', default=[])
    args = parser.parse_args()
    report = check_production_admission(args.package, args.fact_provider, evidence_dir=args.evidence_dir)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report['admitted'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
