"""Compare both explicit mixed-operator hypotheses without approving either."""
import argparse
import copy
import hashlib
import io
import itertools
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from dip_audit_io import read_audit_rows, read_policy, regular_input
from dip_audit_output import write_text
from dip_mixed_expression import row_hash
from dip_table_compiler import is_table_row, lower_table, validate_table_policy
from profile_dip_tables import verify_source_rows
from runtime import evaluate
from rule_syntax import dip_expression

MAX_PDF_BYTES = 8 * 1024 * 1024
MAX_TRUTH_CODES = 12
MAX_MIXED_ROWS = 100


def make_policy(base, row, precedence):
    policy = copy.deepcopy(base)
    policy['mixed_expression_policies'] = {row['id']: {
        'column': 'G', 'source_row_sha256': row_hash(row['raw']), 'precedence': precedence,
        'status': 'draft', 'evidence': [
            'Counterfactual research hypothesis, not an approved source interpretation.',
            'Compare both policies and review distinguishing cases; do not choose by operator convention.']}}
    validate_table_policy(policy)
    return policy


def first_code(node):
    if node['op'] == 'code':
        return node['value']
    if node['op'] == 'alternatives':
        return first_code(node['args'][0])
    raise ValueError('mixed study requires single/alternative principal codes')


def compare_row(row, base):
    variants = {p: lower_table(row, make_policy(base, row, p)) for p in ('and_first', 'or_first')}
    codes = sorted(set(re.split(r'[+|]', re.sub(r'\s+', '', row['raw']['G']))))
    if len(codes) > MAX_TRUTH_CODES:
        raise ValueError('mixed study truth-table code limit exceeded')
    diagnosis = first_code(dip_expression(row['raw']['C'], 'DI'))
    principal = first_code(dip_expression(row['raw']['E'], 'OP'))
    # Only self membership is supplied. This is not a certified dictionary closure.
    dictionary = {'diagnosis': {'code_system': 'synthetic', 'version': 'mixed-study',
                               'closures': {diagnosis: [diagnosis]}}}

    def observe(secondary, complete):
        facts = {'principal_diagnosis': diagnosis, 'principal_procedure': principal,
                 'secondary_procedures': secondary, 'secondary_procedures_complete': complete}
        return {p: evaluate(c['ir']['when'], facts, c['sets'], dictionary) for p, c in variants.items()}

    histogram = Counter()
    witness = None
    tested = 0
    for size in range(len(codes) + 1):
        for subset in itertools.combinations(codes, size):
            result = observe(list(subset), True)
            tested += 1
            histogram[f"{result['and_first']}/{result['or_first']}"] += 1
            if witness is None and result['and_first'] != result['or_first']:
                witness = {'principal_diagnosis': diagnosis, 'principal_procedure': principal,
                           'secondary_procedures': list(subset), 'procedures_complete': True,
                           'observed_predicates': result,
                           'with_incomplete_procedures': observe(list(subset), False)}
    return {
        'id': row['id'], 'source': row['source'], 'raw': row['raw'], 'source_row_sha256': row_hash(row['raw']),
        'status': 'pending_business_review', 'approved': False,
        'hypotheses': {p: {'policy': make_policy(base, row, p)['mixed_expression_policies'][row['id']],
                           'related_predicate': c['ir']['when']['args'][2], 'sets': c['sets'],
                           'source_map': c['source_map']} for p, c in variants.items()},
        'code_name_operator_sequence_matches': re.findall(r'[+|]', row['raw']['G']) ==
                                               re.findall(r'[+|]', row['raw'].get('H', '')),
        'truth_table': {'unique_codes': len(codes), 'complete_subsets_tested': tested,
                       'histogram_and_first_or_first': dict(sorted(histogram.items())),
                       'minimal_distinguishing_case': witness},
        'controls': {'all_codes_complete': observe(codes, True),
                     'all_codes_incomplete': observe(codes, False),
                     'empty_complete': observe([], True), 'empty_incomplete': observe([], False)},
        'scope': 'Synthetic self-only diagnosis closure, fixed matching principal code; predicate experiment, not clinical truth.'}


def pdf_rows(path):
    # Optional audit dependency. Not imported by compiler/runtime or ordinary tests.
    import pypdf
    with regular_input(path, MAX_PDF_BYTES) as stream:
        snapshot = stream.read(MAX_PDF_BYTES + 1)
    if len(snapshot) > MAX_PDF_BYTES:
        raise ValueError('mixed study PDF byte limit exceeded')
    reader = pypdf.PdfReader(io.BytesIO(snapshot), strict=True)
    if len(reader.pages) > 400:
        raise ValueError('mixed study PDF page limit exceeded')
    index = defaultdict(list)
    text_bytes = 0
    for number, page in enumerate(reader.pages, 1):
        text = page.extract_text()
        text_bytes += len(text.encode())
        if text_bytes > 4 * 1024 * 1024:
            raise ValueError('mixed study PDF text limit exceeded')
        # Do not remove pure numeric code continuations, only NUL-encoded page footers.
        text = '\n'.join(line for line in text.splitlines() if not (
            '\x00' in line and re.fullmatch(r'[\x00\d\s]+', line)))
        text = re.sub(r'\s+', '', text)
        matches = list(re.finditer(r'(BX|JC)\d+(?=[A-Z])', text))
        for i, match in enumerate(matches):
            index[match.group()].append({
                'reader_page': number, 'object': page.indirect_reference.idnum,
                'normalized_text': text[match.end():matches[i+1].start() if i+1 < len(matches) else len(text)]})
    return index, {'sha256': hashlib.sha256(snapshot).hexdigest(), 'pages': len(reader.pages),
                   'parser': 'pypdf ' + pypdf.__version__, 'page_numbering': '1-based PDF page tree'}


def profile(workbook, audit_path, policy_path, pdf):
    base, policy_hash = read_policy(policy_path)
    validate_table_policy(base)
    if (base.get('mixed_expression_policies') or base['diagnosis_match'] != 'descendant'
            or base['procedure_match'] != 'exact' or base['related_scope'] != 'secondary_procedures'):
        raise ValueError('mixed study requires the unmodified related-blank research matching assumptions')
    rows, audit_hash = read_audit_rows(audit_path, is_table_row)
    source_hash = verify_source_rows(workbook, rows, base['source_sha256'])
    mixed = [r for r in rows if '+' in r['raw'].get('G', '') and '|' in r['raw'].get('G', '')]
    if len(mixed) > MAX_MIXED_ROWS:
        raise ValueError('mixed study row limit exceeded')
    index, pdf_source = pdf_rows(pdf)
    reviews = []
    for row in sorted(mixed, key=lambda r: int(r['raw']['B'])):
        review = compare_row(row, base)
        matches = index['BX' + row['raw']['B']]
        expected = re.sub(r'\s+', '', ''.join(row['raw'].get(c, '') for c in 'CDEFGH'))
        review['pdf'] = {'matches': matches, 'exact_normalized_row_match':
                         len(matches) == 1 and matches[0]['normalized_text'] == expected}
        review['affected_blank_rows'] = [r['id'] for r in rows
            if r['source']['sheet'] == row['source']['sheet'] and not r['raw'].get('G', '').strip()
            and (r['raw'].get('C'), r['raw'].get('E')) == (row['raw'].get('C'), row['raw'].get('E'))]
        reviews.append(review)
    return {'status': 'draft', 'production_ready': False, 'independent_golden_cases': 0,
            'source_cells_verified': True, 'source_sha256': source_hash,
            'audit_rows_sha256': audit_hash, 'base_policy_sha256': policy_hash, 'pdf_source': pdf_source,
            'summary': {'mixed_rows': len(reviews),
                        'exact_pdf_matches': sum(r['pdf']['exact_normalized_row_match'] for r in reviews),
                        'rows_with_distinguishing_case': sum(r['truth_table']['minimal_distinguishing_case'] is not None for r in reviews),
                        'complete_subsets_tested': sum(r['truth_table']['complete_subsets_tested'] for r in reviews),
                        'mixed_rows_affecting_blank': sum(bool(r['affected_blank_rows']) for r in reviews),
                        'affected_blank_rows': len({x for r in reviews for x in r['affected_blank_rows']})},
            'reviews': reviews,
            'implementation_sha256': {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                                      for name in ('profile_dip_mixed_study.py', 'dip_mixed_expression.py',
                                                   'dip_table_compiler.py', 'runtime.py')},
            'limitations': ['Neither hypothesis is approved; all outcomes are observations, not independent golden expectations.',
                            'Truth tables cover exact related-code membership only, not diagnosis closure or full grouping.',
                            'PDF matching does not establish operator precedence.',
                            'Source-row policies are opt-in drafts; default compiler rejection remains unchanged.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook', type=Path)
    parser.add_argument('audit_rows', type=Path)
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--pdf', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = profile(args.workbook, args.audit_rows, args.policy, args.pdf)
    write_text(args.output, json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report['summary']))


if __name__ == '__main__':
    main()
