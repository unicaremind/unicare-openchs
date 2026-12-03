"""Compile audited official workbooks into a traceable draft report.

This command deliberately refuses to label output production-ready while semantic
blockers remain. It is the bridge between source audit and engine-specific compilers.
"""
import argparse, json
from pathlib import Path
from jsonschema import Draft202012Validator
from dip_compiler import compile_early
from dip_table_compiler import is_table_row, lower_table, validate_table_policy, TableLoweringError
from dip_eligibility import compile_eligibility
from drg_compiler import collect_sets, compile_drg
from cc_mcc import compile_cc_data
from demographic_mapping import validate_mapping
from list_membership import validate_list_policy
from count_intersection import validate_count_policy
from empty_rule_policy import validate_empty_policy, compile_defaults

ROOT=Path(__file__).resolve().parents[1]
def compile_report(audit_dir, decisions_path=None, demographic_mapping=None, list_policy=None, count_policy=None, empty_rule_policy=None, dip_table_policy=None):
    if dip_table_policy is not None:
        validate_table_policy(dip_table_policy)
    if empty_rule_policy is not None:
        validate_empty_policy(empty_rule_policy)
    if count_policy is not None:
        validate_count_policy(count_policy)
    if list_policy is not None:
        validate_list_policy(list_policy)
    if demographic_mapping is not None:
        validate_mapping(demographic_mapping)
    rows=[]; diagnostics=[]
    with (Path(audit_dir)/'rows.jsonl').open(encoding='utf-8') as f:
        for line in f:
            row=json.loads(line); rows.append(row)
            diagnostics.extend(row.get('diagnostics',[]))
    blockers=[d for d in diagnostics if d.get('severity') in ('error','semantic_blocker')]
    approved={}
    if decisions_path:
        schema=json.loads((ROOT/'schemas/semantic-decision.schema.json').read_text())
        for decision in json.loads(Path(decisions_path).read_text()):
            errors=list(Draft202012Validator(schema).iter_errors(decision))
            if errors: blockers.append({'code':'E_DECISION_SCHEMA','detail':errors[0].message})
            elif decision.get('status')=='approved': approved[decision.get('decision_id')]=decision
    compiled=[]; rejected=[]; lowered=[]; table_rejections=[]; table_coverage=[]; eligibility_coverage=[]
    drg_sets = collect_sets(rows)
    ir_validator = Draft202012Validator(json.loads((ROOT/'schemas/rule-ir.schema.json').read_text()))
    for row in rows:
        if row['system'] == 'DIP' and row['kind'] == 'eligibility_rule':
            candidate = compile_eligibility(row)
            eligibility_coverage.append(candidate)
        elif is_table_row(row):
            try:
                candidate = lower_table(row, dip_table_policy)
            except TableLoweringError as error:
                candidate = None
                table_rejections.append({'id': row['id'], 'source': row['source'], **error.diagnostic})
            table_coverage.append({'id': row['id'], 'source': row['source'],
                                   'decision': 'lowered_candidate' if candidate else 'not_lowered',
                                   'diagnostic': None if candidate else table_rejections[-1],
                                   'production_ready': False})
        else:
            candidate = compile_early(row) if row['system'] == 'DIP' else compile_drg(row, drg_sets, demographic_mapping, list_policy, count_policy)
        if candidate is not None and 'ir' in candidate:
            ir_validator.validate(candidate['ir'])
            lowered.append(candidate)
        if row.get('kind') not in ('rule','eligibility_rule','cc_entry','set_member'): continue
        if any(d.get('severity') in ('error','semantic_blocker') for d in row.get('diagnostics',[])):
            rejected.append({'id':row['id'],'source':row['source'],'diagnostics':row['diagnostics']})
        else:
            compiled.append({'source_id':row.get('source_id'),'system':row['system'],'kind':row['kind'],'source':row['source'],'components':row.get('components',{})})
    defaults, default_rejections = compile_defaults(rows, lowered, empty_rule_policy)
    for candidate in defaults:
        ir_validator.validate(candidate['ir'])
    lowered.extend(defaults)
    blockers.extend(default_rejections)
    blockers.extend(table_rejections)
    blockers.extend({'code':item['reason_code'],'severity':'semantic_blocker','detail':item.get('match_policy','unresolved')} for item in eligibility_coverage)
    return {'dip_table_coverage': table_coverage, 'dip_table_rejections': table_rejections, 'dip_eligibility_coverage': eligibility_coverage, 'default_drg_rule_ids': [c['ir']['id'] for c in defaults], 'default_predecessor_rule_ids': {c['ir']['id']: c['default_predecessor_rule_ids'] for c in defaults}, 'default_rejections': default_rejections, 'compiler_version':'0.5.0','status':'draft','production_ready':False,'source_rows':len(rows),'compiled_candidates':compiled,'rejected_rows':rejected,'blocker_count':len(blockers),'approved_decisions':len(approved), 'lowered_candidates':lowered, 'cc_mcc_data':compile_cc_data(rows)}
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('audit_dir'); ap.add_argument('--output', required=True); ap.add_argument('--decisions'); ap.add_argument('--demographic-mapping'); ap.add_argument('--list-policy'); ap.add_argument('--count-policy'); ap.add_argument('--empty-rule-policy'); ap.add_argument('--dip-table-policy'); args=ap.parse_args()
    mapping = json.loads(Path(args.demographic_mapping).read_text(encoding='utf-8')) if args.demographic_mapping else None
    policy = json.loads(Path(args.list_policy).read_text(encoding='utf-8')) if args.list_policy else None
    count = json.loads(Path(args.count_policy).read_text(encoding='utf-8')) if args.count_policy else None
    empty = json.loads(Path(args.empty_rule_policy).read_text(encoding='utf-8')) if args.empty_rule_policy else None
    dip_policy = json.loads(Path(args.dip_table_policy).read_text(encoding='utf-8')) if args.dip_table_policy else None
    report=compile_report(args.audit_dir,args.decisions,mapping,policy,count,empty,dip_policy); Path(args.output).write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'source_rows':report['source_rows'],'compiled_candidates':len(report['compiled_candidates']),'rejected_rows':len(report['rejected_rows']),'production_ready':False},ensure_ascii=False))
    return 2 if report['blocker_count'] else 0
if __name__=='__main__': raise SystemExit(main())
