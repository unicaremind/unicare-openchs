"""Recheck source cells and publish bounded DIP table lowering coverage."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import tempfile
from jsonschema import Draft202012Validator
from dip_table_compiler import TABLES, is_table_row, lower_table, validate_table_policy, TableLoweringError
from inspect_workbooks import inspect_source_isolated as inspect
from dip_audit_io import read_audit_rows, read_policy
from dip_audit_output import write_jsonl, write_text

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_source_rows(workbook, rows, source_hash):
    """Cached row hashes alone do not establish that raw cells match the workbook."""
    expected = defaultdict(dict)
    with tempfile.TemporaryDirectory() as directory:
        info = inspect(workbook, Path(directory))
        if info['sha256'] != source_hash:
            raise ValueError('DIP policy does not match workbook hash')
        with (Path(directory)/(workbook.stem + '.cells.jsonl')).open() as stream:
            for line in stream:
                cell = json.loads(line)
                if cell['sheet'] not in TABLES:
                    continue
                if 'formula' in cell:
                    raise ValueError('DIP source formulas are unsupported')
                column, number = re.fullmatch(r'([A-Z]+)(\d+)', cell['cell']).groups()
                if int(number) > 2:
                    expected[(cell['sheet'], int(number))][column] = cell['value']
    seen = set()
    for row in rows:
        source = row['source']
        key = (source['sheet'], source['row'])
        if key in seen:
            raise ValueError('duplicate DIP source row')
        seen.add(key)
        if (source['sha256'] != source_hash or source['workbook'] != workbook.name
                or row['id'] != f"DIP:{key[0]}:{key[1]}" or row['raw'] != expected.get(key)
                or set(source['cells']) != {column + str(key[1]) for column in expected.get(key, {})}
                or len(source['cells']) != len(set(source['cells']))):
            raise ValueError('DIP audit row differs from source workbook: ' + row['id'])
    if seen != set(expected):
        raise ValueError('DIP audit row coverage differs from source workbook')
    return info['sha256']


def profile_tables(workbook, audit_path, policy_path, ledger_path):
    policy, policy_hash = read_policy(policy_path)
    validate_table_policy(policy)
    rows, audit_hash = read_audit_rows(audit_path, is_table_row)
    source_hash = verify_source_rows(workbook, rows, policy['source_sha256'])
    validator = Draft202012Validator(json.loads((ROOT/'schemas/rule-ir.schema.json').read_text()))
    counts = defaultdict(Counter)
    def ledger_records():
      for row in rows:
        entry = {'id': row['id'], 'source': row['source'], 'production_ready': False}
        try:
            output = lower_table(row, policy)
            validator.validate(output['ir'])
            code = 'lowered_candidate'
            entry.update(decision=code, source_row_sha256=output['source_row_sha256'])
        except TableLoweringError as error:
            code = error.diagnostic['code']
            entry.update(decision='not_lowered', diagnostic=error.diagnostic)
        counts[row['source']['sheet']][code] += 1
        yield json.dumps(entry, ensure_ascii=False, sort_keys=True)
    ledger_hash, _ = write_jsonl(ledger_path,
                                 ledger_records())
    lowered = sum(count['lowered_candidate'] for count in counts.values())
    return {'status': 'draft', 'production_ready': False, 'source_cells_verified': True,
            'source_sha256': source_hash, 'audit_rows_sha256': audit_hash, 'policy_sha256': policy_hash,
            'source_rows': len(rows), 'lowered_candidates': lowered, 'not_lowered': len(rows) - lowered,
            'counts_by_sheet': dict(counts), 'ledger_sha256': ledger_hash,
            'independent_golden_cases': 0,
            'implementation_sha256': {name: sha(ROOT/name) for name in (
                'scripts/dip_table_compiler.py', 'scripts/rule_syntax.py', 'scripts/profile_dip_tables.py',
                'scripts/inspect_workbooks.py', 'scripts/workbook_io.py', 'scripts/workbook_publication.py',
                'scripts/bounded_json.py',
                'scripts/dip_audit_io.py',
                'schemas/dip-table-policy.schema.json', 'schemas/rule-ir.schema.json')},
            'limitations': ['Only basic and merged core tables are counted.',
                            'Lowered candidates require dictionary binding and semantic review before execution.',
                            'No eligibility rules, official combination identifiers or clinical accuracy certification.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook', type=Path)
    parser.add_argument('audit_rows', type=Path)
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--ledger', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = profile_tables(args.workbook, args.audit_rows, args.policy, args.ledger)
    write_text(args.output, json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({key: report[key] for key in ('source_rows', 'lowered_candidates', 'not_lowered', 'production_ready')}))


if __name__ == '__main__':
    main()
