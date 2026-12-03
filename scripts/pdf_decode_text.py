import re,zlib,json,argparse
from pathlib import Path
from pdf_extract_text import parse,cmap_map

def stream(raw):
 sm=raw.find(b'stream'); em=raw.find(b'endstream',sm)
 if sm<0:return raw
 try:return zlib.decompress(raw[sm+6:em].lstrip(b'\r\n').rstrip(b'\r\n'))
 except:return raw

def run(pdf,out):
 objs,pages=parse(pdf); rows=[]
 for pi,(oid,pg) in enumerate(sorted(pages),1):
  fm={}
  for block in re.findall(rb'/Font\s*<<(.*?)>>',pg,re.S):
   for name,num in re.findall(rb'/(\w+)\s+(\d+)\s+\d+\s+R',block):
    fr=objs.get(int(num),b''); tu=re.search(rb'/ToUnicode\s+(\d+)\s+\d+\s+R',fr)
    if tu: fm[name.decode()]=cmap_map(objs.get(int(tu.group(1)),b''))
  refs=[int(x) for x in re.findall(rb'/Contents\s+(\d+)\s+\d+\s+R',pg)]; data=b''.join(stream(objs.get(x,b'')) for x in refs)
  cur={}; outtxt=[]
  for m in re.finditer(rb'/(\w+)\s+[\d.]+\s+Tf|<([0-9A-Fa-f]+)>\s*Tj|\[([^]]+)\]\s*TJ',data):
   if m.group(1): cur['map']=fm.get(m.group(1).decode(),{})
   else:
    vals=[]
    chunks=[]
    if m.group(2): chunks=[m.group(2)]
    else: chunks=re.findall(rb'<([0-9A-Fa-f]+)>',m.group(3))
    mp=cur.get('map',{})
    for c in chunks:
     raw=bytes.fromhex(c.decode()); i=0; s=''
     while i<len(raw):
      hit=None
      for n in (4,2,1):
       if raw[i:i+n] in mp: hit=raw[i:i+n]; break
      if hit is None: s+='�'; i+=2
      else: s+=mp[hit]; i+=len(hit)
     vals.append(s)
    outtxt.append(''.join(vals))
  rows.append({'page':pi,'object':oid,'text':' '.join(outtxt)})
 Path(out).write_text(json.dumps({'pages':rows},ensure_ascii=False,indent=2)+'\n')
if __name__=='__main__':
 a=argparse.ArgumentParser();a.add_argument('pdf');a.add_argument('--output',required=True);x=a.parse_args();run(x.pdf,x.output)
