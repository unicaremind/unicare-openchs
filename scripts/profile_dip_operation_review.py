"""XLSX-bound operation disposition review inventory; never executable policy."""
import argparse
import copy
import hashlib
import json
import re
import tempfile
from collections import Counter
from pathlib import Path

from dip_audit_io import read_audit_rows, read_policy
from dip_audit_output import write_text
from dip_conservative import ConservativeProvider, compile_data, canonical_hash, SHEET
from dip_table_compiler import is_table_row, lower_table, TableLoweringError, validate_table_policy
from profile_dip_auxiliary import _is_auxiliary, _verify_rows
from profile_dip_blank_study import row_evidence
from profile_dip_tables import verify_source_rows
from rule_syntax import OP_CODE
from dip_compiler import compile_neonatal
from inspect_workbooks import inspect_source_isolated

MAX_CORE_ROWS = 25_000
MAX_REFERENCE_PAIRS = 10_000
MAX_EXPRESSION_CHARS = 8192
MAX_OPERANDS = 64
EARLY_SHEET = '一、先期分组'
SUPPLEMENTAL_COLUMNS = {
    EARLY_SHEET: ('F',),
    '三、诊断辅助细分-烧伤类病种': ('G', 'I'),
    '三、诊断辅助细分-肿瘤类病种': ('G',),
    '三、诊断辅助细分-结核类病种': ('E',),
    '六、基层病种': ('D',),
}
MAX_SUPPLEMENTAL_ROWS = 1000


def verify_early_rows(workbook, rows, source_hash):
    """Verify the entire early sheet, including the second demographic header."""
    with tempfile.TemporaryDirectory() as directory:
        info = inspect_source_isolated(workbook, Path(directory))
        if info['sha256'] != source_hash:
            raise ValueError('operation review early workbook snapshot mismatch')
        expected = {}
        with (Path(directory)/(workbook.stem+'.cells.jsonl')).open() as stream:
            for line in stream:
                cell = json.loads(line)
                if cell['sheet'] != EARLY_SHEET:
                    continue
                if 'formula' in cell:
                    raise ValueError('operation review early formulas unsupported')
                column, number = re.fullmatch(r'([A-Z]+)(\d+)', cell['cell']).groups()
                expected.setdefault(int(number), {})[column] = cell['value']
        seen = set()
        for row in rows:
            source = row['source']; number = source['row']
            if (number in seen or row['system'] != 'DIP' or source['sheet'] != EARLY_SHEET
                    or source['sha256'] != source_hash or source['workbook'] != workbook.name
                    or row['id'] != f'DIP:{EARLY_SHEET}:{number}' or row['raw'] != expected.get(number)
                    or set(source['cells']) != {f'{column}{number}' for column in expected.get(number, {})}
                    or len(source['cells']) != len(set(source['cells']))):
                raise ValueError('operation review early audit differs from workbook')
            seen.add(number)
        if seen != set(expected):
            raise ValueError('operation review early audit coverage differs from workbook')


def add_supplemental_review(report, rows, source_hash):
    """Attach lexical inventories only; no supplemental row becomes a candidate."""
    if len(rows) > MAX_SUPPLEMENTAL_ROWS:
        raise ValueError('operation review supplemental row limit exceeded')
    reviews = {entry['code']: entry for entry in report['reviews']}
    scans, seen, counts = [], set(), Counter()
    additions = {code: [] for code in reviews}
    pairs = 0
    for row in sorted(rows, key=lambda row: row['id']):
        source, raw = row['source'], row['raw']
        sheet = source['sheet']
        if (row['system'] != 'DIP' or sheet not in SUPPLEMENTAL_COLUMNS
                or source['sha256'] != source_hash or row['id'] in seen):
            raise ValueError('invalid supplemental operation review row/source')
        seen.add(row['id'])
        # Source shape, not an editable audit kind alone, selects data rows.
        is_rule = (str(raw.get('A', '')).isdigit() if sheet == '六、基层病种'
                   else raw.get('A') == ('XQ' if sheet == EARLY_SHEET else 'FZ'))
        if (row['kind'] == 'rule') != is_rule:
            raise ValueError('supplemental operation review classification mismatch')
        if not is_rule:
            continue
        columns = SUPPLEMENTAL_COLUMNS[sheet]
        disposition = 'operation_columns_scanned'
        if sheet == EARLY_SHEET and raw.get('D') != '所有诊断':
            if compile_neonatal(row) is None:
                raise ValueError('unsupported early demographic row in operation review')
            columns = ()
            disposition = 'recognized_neonatal_demographics'
        matches = []
        for column in columns:
            for code in sorted(operation_tokens(raw.get(column, '')) & reviews.keys()):
                pairs += 1
                if pairs + report['reference_pairs'] > MAX_REFERENCE_PAIRS:
                    raise ValueError('operation review reference pair limit exceeded')
                reference = {'source_row': copy.deepcopy(row_evidence(row)),
                             'cell': f'{column}{source["row"]}', 'field': None,
                             'scope_status': 'requires_independent_review',
                             'lowering': 'inventory_only', 'match_kind': 'exact_lexical_token',
                             'clinical_match_established': False}
                additions[code].append(reference)
                matches.append({'code': code, 'cell': reference['cell']})
        scans.append({'source_row': copy.deepcopy(row_evidence(row)),
                      'columns_scanned': list(columns), 'disposition': disposition, 'matches': matches})
        counts[sheet] += 1
    # Publish additions only after the complete scan succeeds.
    for code, review in reviews.items():
        review['supplemental_references'] = additions[code]
    report['supplemental_scan'] = {
        'rule_rows': len(scans), 'counts_by_sheet': dict(sorted(counts.items())),
        'source_rows_sha256': canonical_hash([
            {'id': row['id'], 'evidence_sha256': canonical_hash(row_evidence(row))}
            for row in sorted(rows, key=lambda row: row['id'])]),
        'reference_pairs': pairs, 'scans': scans,
        'scope_status': 'inventory_only', 'production_ready': False,
    }


def operation_tokens(value):
    """Lexical references only: deliberately assign no AND/OR precedence."""
    if not isinstance(value, str) or len(value) > MAX_EXPRESSION_CHARS:
        raise ValueError('operation review expression type or size invalid')
    text = re.sub(r'\s+', '', value)
    if not text:
        return set()
    tokens = re.split(r'[+|]', text)
    if len(tokens) > MAX_OPERANDS or any(not re.fullmatch(OP_CODE, token) for token in tokens):
        raise ValueError('operation review expression unsupported or operand limit exceeded')
    return set(tokens)


def study_rows(core, operations, policy):
    """Analyze already verified rows; callers must establish XLSX coverage."""
    validate_table_policy(policy)
    if (policy['principal_blank'] != 'conservative_treatment'
            or policy['related_blank'] != 'unrestricted'
            or policy.get('mixed_expression_policies')):
        raise ValueError('operation review requires conservative blank study with mixed rows unresolved')
    if len(core) > MAX_CORE_ROWS:
        raise ValueError('operation review core row limit exceeded')
    data = compile_data(operations, policy['source_sha256'])
    provider = ConservativeProvider(data, {
        'status': 'draft', 'source_sha256': policy['source_sha256'], 'data_sha256': canonical_hash(data),
        'procedure_code_system': 'unverified', 'procedure_code_system_version': 'unverified',
        'scope': 'all_procedures', 'matching': 'exact', 'unlisted': 'nonconservative',
        'restricted_or_conditional': 'unknown', 'incomplete': 'unknown',
        'evidence': ['Lexical source review only; no code identity certification or execution.'],
    })
    reviews = {}
    for row in data['rows']:
        code = row['raw']['A']
        action = provider.entries[code]['action']
        if action == 'conservative':
            continue
        reviews[code] = {
            'code': code, 'action': action, 'operation': copy.deepcopy(row),
            'status': 'pending_business_review', 'approved': False, 'action_applied': False,
            'references': [],
            'required_decisions': [
                'principal_input_handling', 'secondary_operation_scope',
                'cross_phase_priority_and_fallback', 'independent_case_validation',
            ] + (['official_diagnosis_closures', 'condition_pass_and_fail_disposition']
                 if action == 'conditional_principal' else []),
        }
    outcomes, seen, pairs = Counter(), set(), 0
    for row in core:
        if (not is_table_row(row) or row['source']['sha256'] != policy['source_sha256']
                or row['id'] in seen):
            raise ValueError('invalid or duplicate operation review core row/source')
        seen.add(row['id'])
        try:
            lower_table(row, policy)
            lowering = 'lowered_candidate'
        except TableLoweringError as error:
            lowering = error.diagnostic['code']
        outcomes[lowering] += 1
        columns = ('E', 'G') if row['source']['sheet'] == '二、并项规则下的核心病种' else ('E',)
        for column in columns:
            # Include references from rejected mixed rows, without lowering
            # their expression or inventing a precedence for the report.
            for code in sorted(operation_tokens(row['raw'].get(column, '')) & reviews.keys()):
                pairs += 1
                if pairs > MAX_REFERENCE_PAIRS:
                    raise ValueError('operation review reference pair limit exceeded')
                reviews[code]['references'].append({
                    'core': copy.deepcopy(row_evidence(row)), 'cell': f'{column}{row["source"]["row"]}',
                    'field': 'principal_procedure' if column == 'E' else policy['related_scope'],
                    'lowering': lowering, 'match_kind': 'exact_lexical_token',
                    'clinical_match_established': False,
                })
    ordered = [reviews[code] for code in sorted(reviews)]
    for review in ordered:
        review['references'].sort(key=lambda ref: (ref['core']['id'], ref['cell']))
        review['reference_counts'] = dict(sorted(Counter(ref['field'] for ref in review['references']).items()))
    return {
        'status': 'draft', 'artifact_kind': 'operation_disposition_review', 'production_ready': False,
        'approved': False, 'independent_golden_cases': 0, 'core_rows': len(core),
        # Hash every scanned row, including rows without a lexical reference.
        # Individual evidence digests avoid assembling another full raw corpus.
        'core_rows_sha256': canonical_hash([
            {'id': row['id'], 'evidence_sha256': canonical_hash(row_evidence(row))}
            for row in sorted(core, key=lambda row: row['id'])]),
        'operation_data_sha256': canonical_hash(data),
        'operation_source_rows': len(data['rows']), 'review_rows': len(ordered),
        'action_counts': dict(sorted(Counter(review['action'] for review in ordered).items())),
        'lowering_counts': dict(sorted(outcomes.items())), 'reference_pairs': pairs,
        'referenced_core_rows': len({ref['core']['id'] for review in ordered for ref in review['references']}),
        'rows_without_lexical_reference': sum(not review['references'] for review in ordered),
        'reviews': ordered,
        'limitations': [
            'Core references cover basic and merged E/G cells; supplemental_scan, when present, inventories early, burn, tumor, tuberculosis and primary-care operation columns separately.',
            'Exact lexical tokens do not establish predicate truth, dictionary descendants, clinical eligibility or a final group.',
            'Related-cell references do not mean a principal-only restriction applies to secondary operations.',
            'No lexical reference is not clearance; declared principal review can block candidates without any operation predicate.',
            'Mixed rows remain rejected and present only as source references; no precedence is selected.',
            'No exclusion, deletion, reselection, dominance edge or fallback action is approved by this report.',
        ],
    }


def profile(workbook, audit_path, policy_path):
    base, policy_hash = read_policy(policy_path)
    validate_table_policy(base)
    selected, audit_hash = read_audit_rows(audit_path, lambda row: is_table_row(row) or _is_auxiliary(row)
                                          or (row['system'] == 'DIP' and row['source']['sheet'] == EARLY_SHEET))
    core = [row for row in selected if is_table_row(row)]
    auxiliary = [row for row in selected if _is_auxiliary(row)]
    source_hash = verify_source_rows(workbook, core, base['source_sha256'])
    auxiliary, auxiliary_hash = _verify_rows(workbook, auxiliary)
    if source_hash != auxiliary_hash:
        raise ValueError('operation review workbook changed between verification snapshots')
    early = [row for row in selected if row['source']['sheet'] == EARLY_SHEET]
    verify_early_rows(workbook, early, source_hash)
    policy = copy.deepcopy(base)
    policy['principal_blank'] = 'conservative_treatment'
    report = study_rows(core, auxiliary, policy)
    supplemental = early + [row for row in auxiliary if row['source']['sheet'] in SUPPLEMENTAL_COLUMNS]
    add_supplemental_review(report, supplemental, source_hash)
    report.update(source_cells_verified=True, source_sha256=source_hash,
                  audit_rows_sha256=audit_hash, base_policy_sha256=policy_hash,
                  research_policy=policy, research_policy_sha256=canonical_hash(policy),
                  implementation_sha256={name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                                         for name in ('profile_dip_operation_review.py', 'dip_conservative.py',
                                                      'dip_table_compiler.py', 'rule_syntax.py', 'dip_compiler.py')})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook', type=Path)
    parser.add_argument('audit_rows', type=Path)
    parser.add_argument('--base-policy', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    report = profile(args.workbook, args.audit_rows, args.base_policy)
    write_text(args.output, json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({key: report[key] for key in ('review_rows', 'action_counts', 'reference_pairs',
                                                  'referenced_core_rows', 'rows_without_lexical_reference',
                                                  'lowering_counts', 'production_ready')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
