"""Source-verified research inventory for blank DIP operation conditions.

Emits review proposals, never executable coverage edges or a runnable package.
"""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from dip_audit_io import read_audit_rows, read_policy
from dip_audit_output import write_text
from dip_table_compiler import is_table_row, lower_table, TableLoweringError, validate_table_policy
from profile_dip_tables import verify_source_rows
from profile_dip_auxiliary import _is_auxiliary, _verify_rows

MERGE = '二、并项规则下的核心病种'
OPERATIONS = '五、不纳入分组的主要手术操作'
MAX_REVIEW_PAIRS = 10_000


def row_evidence(row):
    return {'id': row['id'], 'source': row['source'], 'raw': row['raw'],
            'source_row_sha256': hashlib.sha256(json.dumps(
                row['raw'], ensure_ascii=False, sort_keys=True,
                separators=(',', ':')).encode()).hexdigest()}


def study_rows(rows, policy):
    """Internal analysis over verified rows; exact-expression pairs are not exhaustive."""
    validate_table_policy(policy)
    if policy['principal_blank'] != 'reject' or policy['related_blank'] != 'unrestricted':
        raise ValueError('study requires principal_blank=reject and related_blank=unrestricted')
    ids = [r['id'] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate study row')
    outcomes, counts = {}, Counter()
    nonblank = defaultdict(list)
    blanks = []
    for row in rows:
        if not is_table_row(row) or row['source']['sha256'] != policy['source_sha256']:
            raise ValueError('invalid study row or source hash')
        try:
            lower_table(row, policy)
            decision = 'lowered_candidate'
        except TableLoweringError as error:
            decision = error.diagnostic['code']
        outcomes[row['id']] = decision
        counts[decision] += 1
        if row['source']['sheet'] == MERGE:
            if row['raw'].get('G', '').strip():
                nonblank[(row['raw'].get('C', ''), row['raw'].get('E', ''))].append(row)
            else:
                blanks.append(row)
    reviews = []
    pairs = 0
    for row in sorted(blanks, key=lambda r: r['id']):
        siblings = sorted(nonblank[(row['raw'].get('C', ''), row['raw'].get('E', ''))],
                          key=lambda r: r['id'])
        pairs += len(siblings)
        if pairs > MAX_REVIEW_PAIRS:
            raise ValueError('DIP blank study review pair limit exceeded')
        unresolved = [r['id'] for r in siblings if outcomes[r['id']] != 'lowered_candidate']
        reviews.append({
            'blank': row_evidence(row), 'lowering': outcomes[row['id']],
            'review_state': 'blocked_by_uncompiled_sibling' if unresolved else
                            'requires_dominance_review' if siblings else 'no_exact_key_sibling',
            'uncompiled_sibling_ids': unresolved,
            'more_specific_rows': [dict(row_evidence(r), lowering=outcomes[r['id']]) for r in siblings],
            'proposed_relation': 'more_specific_dominates_blank' if siblings else None,
            'approved': False,
        })
    return {'counts': dict(sorted(counts.items())), 'merge_blank_rows': len(blanks),
            'exact_key_pairs': pairs,
            'review_counts': dict(sorted(Counter(r['review_state'] for r in reviews).items())),
            'overlap_reviews': [r for r in reviews if r['more_specific_rows']]}


def profile(workbook, audit_path, policy_path):
    policy, policy_hash = read_policy(policy_path)
    validate_table_policy(policy)
    # One audit read and digest for both core and auxiliary verification.
    selected, audit_hash = read_audit_rows(audit_path, lambda r: is_table_row(r) or _is_auxiliary(r))
    core = [r for r in selected if is_table_row(r)]
    auxiliary = [r for r in selected if _is_auxiliary(r)]
    source_hash = verify_source_rows(workbook, core, policy['source_sha256'])
    auxiliary, auxiliary_hash = _verify_rows(workbook, auxiliary)
    if source_hash != auxiliary_hash:
        raise ValueError('workbook changed between core and auxiliary verification')
    report = study_rows(core, policy)
    operations = [r for r in auxiliary if r['source']['sheet'] == OPERATIONS
                  and r['kind'] == 'eligibility_rule']
    notes = Counter(r['raw'].get('C', '') for r in operations)
    examples = defaultdict(list)
    for row in operations:
        note = row['raw'].get('C', '')
        if len(examples[note]) < 3:
            examples[note].append(row_evidence(row))
    report.update(status='draft', production_ready=False, source_cells_verified=True,
                  source_sha256=source_hash, audit_rows_sha256=audit_hash,
                  policy_sha256=policy_hash, independent_golden_cases=0,
                  conservative_treatment={
                      'source_rows': len(operations), 'action_text_counts': dict(sorted(notes.items())),
                      'examples_by_action_text': dict(sorted(examples.items())),
                      'executable': False,
                      'remaining_requirements': ['code_matching_and_dictionary', 'procedure_view_scope',
                                                 'phase_precedence', 'unknown_handling', 'independent_cases']},
                  limitations=[
                      'Candidate counts are conditional research compilation, not final grouping coverage.',
                      'Proposed relations require review; no executable coverage graph or package is emitted.',
                      'Uncompiled siblings remain visible and block treating blank candidates as completed fallbacks.',
                      'Exact C/E expression equality misses set intersections and dictionary-descendant overlaps.',
                      'Basic blank conditions, mixed precedence and conservative-treatment execution remain blocked.'])
    report['implementation_sha256'] = {
        name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        for name in ('profile_dip_blank_study.py', 'dip_table_compiler.py', 'rule_syntax.py',
                     'profile_dip_tables.py', 'profile_dip_auxiliary.py')}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook', type=Path)
    parser.add_argument('audit_rows', type=Path)
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = profile(args.workbook, args.audit_rows, args.policy)
    write_text(args.output, json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: report[k] for k in ('counts', 'review_counts', 'exact_key_pairs',
                                           'production_ready')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
