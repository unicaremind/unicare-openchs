"""Export source-verified conservative research components, not a complete grouper."""
import argparse
import copy
import hashlib
import json
import tempfile
from collections import Counter
from pathlib import Path
from jsonschema import Draft202012Validator
from dip_audit_io import read_audit_rows, read_policy
from dip_audit_output import write_text
from dip_conservative import compile_data, ConservativeProvider, canonical_hash
from dip_table_compiler import is_table_row, lower_table, TableLoweringError
from profile_dip_auxiliary import _is_auxiliary, _verify_rows
from profile_dip_tables import verify_source_rows


def build(workbook, audit_path, base_policy_path, output, code_system, version):
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise ValueError('conservative study output must not exist')
    base, base_hash = read_policy(base_policy_path)
    rows, audit_hash = read_audit_rows(audit_path, lambda r: is_table_row(r) or _is_auxiliary(r))
    core = [r for r in rows if is_table_row(r)]
    auxiliary = [r for r in rows if _is_auxiliary(r)]
    source_hash = verify_source_rows(workbook, core, base['source_sha256'])
    auxiliary, auxiliary_hash = _verify_rows(workbook, auxiliary)
    if source_hash != auxiliary_hash:
        raise ValueError('conservative study workbook changed during verification')
    data = compile_data(auxiliary, source_hash)
    policy = {'status': 'draft', 'source_sha256': source_hash, 'data_sha256': canonical_hash(data),
              'procedure_code_system': code_system, 'procedure_code_system_version': version,
              'scope': 'all_procedures', 'matching': 'exact', 'unlisted': 'nonconservative',
              'restricted_or_conditional': 'unknown', 'incomplete': 'unknown',
              'evidence': ['Research assumption: all original principal/secondary codes must be explicitly conservative.',
                           'Source action notes are preserved; restricted and conditional actions remain unresolved.',
                           'Code system/version supplied by caller, not certified by this exporter.']}
    provider = ConservativeProvider(data, policy)
    table_policy = copy.deepcopy(base)
    table_policy['principal_blank'] = 'conservative_treatment'
    table_policy['evidence'].append('Explicit conservative candidate fact; no original operation is deleted or replaced.')
    counts = Counter()
    validator = Draft202012Validator(json.loads((Path(__file__).resolve().parents[1]/'schemas/rule-ir.schema.json').read_text()))
    for row in core:
        try:
            candidate = lower_table(row, table_policy)
            validator.validate(candidate['ir'])
            counts['lowered_candidate'] += 1
        except TableLoweringError as error:
            counts[error.diagnostic['code']] += 1
    documents = {'dip-conservative-data.json': data, 'dip-conservative-policy.json': policy,
                 'dip-table-policy.json': table_policy}
    texts = {name: json.dumps(doc, ensure_ascii=False, indent=2)+'\n' for name,doc in documents.items()}
    report = {'status': 'draft', 'production_ready': False, 'artifact_kind': 'research_components',
              'source_cells_verified': True, 'source_sha256': source_hash, 'audit_rows_sha256': audit_hash,
              'base_policy_sha256': base_hash, 'data_sha256': policy['data_sha256'],
              'procedure_code_system': code_system, 'procedure_code_system_version': version,
              'code_identity_certified': False, 'operation_source_rows': len(data['rows']),
              'action_counts': dict(sorted(provider.counts.items())), 'table_counts': dict(sorted(counts.items())),
              'file_sha256': {name:hashlib.sha256(text.encode()).hexdigest() for name,text in texts.items()},
              'independent_golden_cases': 0,
              'implementation_sha256': {name:hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                  for name in ('build_dip_conservative_study.py', 'dip_conservative.py', 'dip_table_compiler.py',
                               'dip_engine.py', 'load_package.py', 'runtime.py', 'case_adapter.py',
                               'code_dictionary.py')},
              'schema_sha256': {name:hashlib.sha256(
                  (Path(__file__).resolve().parents[1]/'schemas'/name).read_bytes()).hexdigest()
                  for name in ('medical-case.schema.json', 'dip-conservative-policy.schema.json',
                               'rule-ir.schema.json')},
              'limitations': ['Not a runnable or production-approved package; dictionary and complete phase graph absent.',
                              'All-procedure scope and exact code matching are explicit research assumptions.',
                              '87 restricted and 7 conditional source actions are not executed as exclusion/reselection.',
                              'Declared operation review blocks unresolved principal restrictions/conditions and missing principal input in incomplete cases; no official disposition is inferred.',
                              'All candidates keep original operations and must share the operation policy source hash; cross-workbook applicability is unsupported.',
                              'Recorded implementation/schema hashes identify selected execution dependencies, not a complete reproducible environment.',
                              'Row/data hashes prove internal binding, not publisher identity or authenticated approval.']}
    texts['summary.json'] = json.dumps(report, ensure_ascii=False, indent=2)+'\n'
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.dip-conservative-') as temporary:
        staged = Path(temporary)/'components'
        staged.mkdir()
        for name, text in texts.items():
            write_text(staged/name, text)
        if output.exists() or output.is_symlink():
            raise ValueError('conservative study output already exists')
        staged.rename(output)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook', type=Path)
    parser.add_argument('audit_rows', type=Path)
    parser.add_argument('--base-policy', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--procedure-code-system', required=True)
    parser.add_argument('--procedure-version', required=True)
    args = parser.parse_args()
    report = build(args.workbook, args.audit_rows, args.base_policy, args.output,
                   args.procedure_code_system, args.procedure_version)
    print(json.dumps({k:report[k] for k in ('operation_source_rows','action_counts','table_counts','production_ready')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
