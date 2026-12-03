import json,re,argparse,hashlib
from pathlib import Path

def catalog(path):
 x=json.loads(Path(path).read_text())['pages']; sections=[]
 keys=['一、先期分组','二、并项规则','三、诊断辅助细分','四、基础规则','五 、 不纳入分组','六、基层病种','六 、基层病种']
 for p in x:
  t=p['text']
  hit=next((k for k in keys if k in t),None)
  if hit: sections.append({'section':hit,'page':p['page'],'object':p['object']})
 rows=[]
 for p in x:
  codes=sorted(set(re.findall(r'(?<![A-Za-z0-9])(?:[A-Z]\d{2}(?:\.\d{1,4})?|\d{2}\.\d{2,4}(?:x\d{3})?)(?![A-Za-z0-9])',p['text'])))
  if codes: rows.append({'page':p['page'],'object':p['object'],'code_count':len(codes),'codes':codes[:200]})
 return {'source_sha256':hashlib.sha256(Path(path).read_bytes()).hexdigest(),'sections':sections,'pages_with_codes':rows,'summary':{'pages':len(x),'pages_with_codes':len(rows),'unique_codes':len(set(c for r in rows for c in r['codes']))}}
if __name__=='__main__':
 a=argparse.ArgumentParser();a.add_argument('text');a.add_argument('--output',required=True);z=catalog(a.parse_args().text);Path(a.parse_args().output).write_text(json.dumps(z,ensure_ascii=False,indent=2)+'\n');print(json.dumps(z['summary'],ensure_ascii=False))
