"""Build a traceable, non-production package from the official source audit."""
import argparse, json, hashlib
from pathlib import Path
from compile_rules import compile_report
ROOT=Path(__file__).resolve().parents[1]
def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def build(audit_dir, output, dip_table_policy=None):
    out=Path(output); out.mkdir(parents=True, exist_ok=True); rows=[]
    with (Path(audit_dir)/'rows.jsonl').open(encoding='utf-8') as f: rows=[json.loads(x) for x in f]
    compiled = compile_report(audit_dir, dip_table_policy=dip_table_policy)
    candidates = {item['ir']['id']: item for item in compiled['lowered_candidates']}
    rules=[]; source_map=[]; coverage=[]; decisions=[]; sets={}
    for item in candidates.values():
        for name, members in item['sets'].items():
            if name in sets and sets[name] != members:
                raise ValueError('conflicting exported set: ' + name)
            sets[name] = members
    for r in rows:
        if r['kind'] in ('rule','eligibility_rule','cc_entry','set_member'):
            item = candidates.get(r['id'])
            coverage.append({'source_id':r['id'], 'decision':'lowered_candidate' if item else 'not_lowered',
                             'source':r['source'], 'production_ready':False,
                             'diagnostic_codes':[d['code'] for d in r['diagnostics']]})
            source_map.append({'source_id':r['id'],'source':r['source'],
                               'expressions':item['source_map'] if item else {},
                               'sets':item.get('set_sources', {}) if item else {},
                               **({'source_row_sha256':item['source_row_sha256']} if item and 'source_row_sha256' in item else {})})
            if item:
                rules.append(item['ir'])
        for d in r['diagnostics']:
            if d['severity'] not in ('error', 'semantic_blocker'):
                continue
            source = r['source']
            cells = [d['cell']] if d.get('cell') else source['cells']
            identity = [source['sha256'], source['sheet'], cells, d['code']]
            decision_id = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode('utf-8')).hexdigest()
            decisions.append({'decision_id':decision_id, 'code':d['code'], 'status':'pending',
                              'workbook_sha256':source['sha256'], 'sheet':source['sheet'], 'cells':cells,
                              'interpretation':None, 'evidence':[], 'reviewer':None,
                              'verification_cases':[], 'supersedes':None})
    for name,data in [('rules.jsonl',rules),('source-map.jsonl',source_map),('coverage.jsonl',coverage)]:
        with (out/name).open('w',encoding='utf-8') as f:
            for x in data:f.write(json.dumps(x,ensure_ascii=False,separators=(',',':'))+'\n')
    (out/'semantic-decisions.json').write_text(json.dumps(decisions,ensure_ascii=False,indent=2)+'\n')
    (out/'sets.json').write_text(json.dumps(sets,ensure_ascii=False,sort_keys=True)+'\n')
    if dip_table_policy is not None:
        (out/'dip-table-policy.json').write_text(json.dumps(dip_table_policy,ensure_ascii=False,indent=2)+'\n')
    with (out/'dip-table-coverage.jsonl').open('w',encoding='utf-8') as stream:
        for item in compiled['dip_table_coverage']:
            stream.write(json.dumps(item,ensure_ascii=False)+'\n')
    with (out/'dip-eligibility-coverage.jsonl').open('w',encoding='utf-8') as stream:
        for item in compiled.get('dip_eligibility_coverage', []):
            stream.write(json.dumps(item,ensure_ascii=False)+'\n')
    if compiled['cc_mcc_data'] is not None:
        (out/'cc-mcc-data.json').write_text(json.dumps(compiled['cc_mcc_data'],ensure_ascii=False)+'\n')
    notice=ROOT/'docs/62fef3f04e664dd388bacf18c893b035.txt'; (out/'source-notice.sha256').write_text(sha(notice)+'\n')
    report={'status':'draft','production_ready':False,'source_rows':len(rows),'rules':len(rules),'coverage':len(coverage),'pending_decisions':len(decisions),'notice_sha256':sha(notice),
            'rules_by_system':{system:sum(r['system']==system for r in rules) for system in ('DRG','DIP')},
            'artifact_kind':'candidate_review_bundle',
            'limitation':'Mixed-system review export, not an executable package; hierarchy, dictionary and semantics remain unverified.'}
    (out/'draft-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n'); return report
if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('audit_dir'); ap.add_argument('--output',required=True); ap.add_argument('--dip-table-policy'); a=ap.parse_args()
    policy=json.loads(Path(a.dip_table_policy).read_text()) if a.dip_table_policy else None
    print(json.dumps(build(a.audit_dir,a.output,policy),ensure_ascii=False))
