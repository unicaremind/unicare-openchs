import re,zlib,json,argparse
from pathlib import Path

def parse(path):
 b=Path(path).read_bytes(); objs={}
 # direct objects
 for m in re.finditer(rb'(\d+)\s+(\d+)\s+obj\s*(.*?)\s*endobj',b,re.S): objs[int(m.group(1))]=m.group(3)
 # expand object streams
 for n,raw in list(objs.items()):
  if b'/Type/ObjStm' not in raw and b'/Type /ObjStm' not in raw: continue
  sm=raw.find(b'stream'); em=raw.find(b'endstream',sm)
  if sm<0: continue
  try: dec=zlib.decompress(raw[sm+6:em].lstrip(b'\r\n').rstrip(b'\r\n'))
  except: continue
  first=int(re.search(rb'/First\s+(\d+)',raw).group(1)); pairs=list(map(int,re.findall(rb'\d+',dec[:first]))); body=dec[first:]
  for i in range(0,len(pairs),2):
   oid,off=pairs[i],pairs[i+1]; end=pairs[i+3] if i+3<len(pairs) else len(body); objs[oid]=body[off:end]
 pages=[]
 for oid,raw in objs.items():
  if re.search(rb'/Type\s*/Page\b|/Type\s*/Page\b',raw): pages.append((oid,raw))
 return objs,pages

def text_from(raw):
 sm=raw.find(b'stream'); em=raw.find(b'endstream',sm)
 if sm>=0:
  try: raw=zlib.decompress(raw[sm+6:em].lstrip(b'\r\n').rstrip(b'\r\n'))
  except: pass
 out=[]
 for x in re.findall(rb'\((?:\\.|[^\\)])*\)\s*Tj|<([0-9A-Fa-f]+)>\s*Tj',raw):
  if isinstance(x,bytes) and x: out.append(bytes.fromhex(x.decode()).decode('utf-16-be','ignore'))
 for m in re.finditer(rb'\((.*?)\)\s*Tj',raw,re.S):
  s=m.group(1).replace(rb'\\(',b'(').replace(rb'\\)',b')'); out.append(s.decode('latin1','ignore'))
 return ''.join(out)
if __name__=='__main__':
 ap=argparse.ArgumentParser(); ap.add_argument('pdf'); ap.add_argument('--output',required=True); a=ap.parse_args(); objs,pages=parse(a.pdf); rows=[]
 for i,(oid,r) in enumerate(sorted(pages),1):
  refs=[int(x) for x in re.findall(rb'/Contents\s+(\d+)\s+\d+\s+R',r)]
  rr=b''.join(objs.get(x,b'') for x in refs)
  rows.append({'page':i,'object':oid,'contents':refs,'raw_bytes':len(rr),'text':text_from(rr)})
 Path(a.output).write_text(json.dumps({'pages':len(rows),'rows':rows},ensure_ascii=False,indent=2)+'\n')
 print('pages',len(rows),'objects',len(objs))

def cmap_map(raw):
 sm=raw.find(b'stream'); em=raw.find(b'endstream',sm)
 if sm>=0:
  try: raw=zlib.decompress(raw[sm+6:em].lstrip(b'\r\n').rstrip(b'\r\n'))
  except: pass
 out={}
 for a,b in re.findall(rb'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>',raw):
  try: out[bytes.fromhex(a.decode())]=chr(int(b,16))
  except: pass
 return out
