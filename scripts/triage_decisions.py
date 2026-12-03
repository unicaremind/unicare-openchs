"""Prioritize pending semantic decisions from the official workbook audit."""
import argparse, collections, json
from pathlib import Path
def main(audit_dir, output):
    counts=collections.Counter(); by_sheet=collections.defaultdict(collections.Counter); examples={}
    with (Path(audit_dir)/'diagnostics.jsonl').open(encoding='utf-8') as f:
        for line in f:
            d=json.loads(line); code=d['code']; sheet=d['source']['sheet']; counts[code]+=1; by_sheet[code][sheet]+=1
            examples.setdefault(code, {'source':d['source'],'cell':d.get('cell'),'detail':d.get('detail')})
    rows=[{'code':c,'count':n,'severity':'error' if c.startswith('E_') else 'semantic_blocker','sheets':dict(sorted(by_sheet[c].items())),'example':examples[c]} for c,n in counts.most_common()]
    report={'status':'pending','total':sum(counts.values()),'decision_types':rows,'recommended_order':['E_MIXED_PRECEDENCE','S_EMPTY_RULE','S_CC_EXCLUSION','S_CODE_MATCH','S_FIELD_MAPPING','S_LIST_MEMBERSHIP','S_COMBINATION','S_ELIGIBILITY','S_PRIMARY_CARE','S_NOTE']}
    Path(output).write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n'); print(json.dumps({'total':report['total'],'types':len(rows)},ensure_ascii=False))
if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('audit_dir'); p.add_argument('--output',required=True); x=p.parse_args(); main(x.audit_dir,x.output)
