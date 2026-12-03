"""Inventory DIP auxiliary and eligibility tables without inventing semantics."""
import argparse, hashlib, json, re, tempfile
from collections import Counter, defaultdict
from pathlib import Path
from inspect_workbooks import inspect_source_isolated as inspect
from dip_audit_io import read_audit_rows
from dip_audit_output import write_jsonl, write_text

ROOT = Path(__file__).resolve().parents[1]
SHEETS = {
    '三、诊断辅助细分-烧伤类病种': 'aux_burn',
    '三、诊断辅助细分-肿瘤类病种': 'aux_tumor',
    '三、诊断辅助细分-结核类病种': 'aux_tb',
    '附表—结核耐药诊断': 'tb_resistance_dictionary',
    '五、不纳入分组的主要诊断': 'eligibility_diagnosis',
    '五、不纳入分组的主要手术操作': 'eligibility_procedure',
    '六、基层病种': 'primary_care',
}

def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def verify_rows(workbook, audit_path):
    rows, _ = read_audit_rows(audit_path, _is_auxiliary)
    return _verify_rows(workbook, rows)

def _is_auxiliary(row):
    return row['system'] == 'DIP' and row['source']['sheet'] in SHEETS

def _verify_rows(workbook, rows):
    with tempfile.TemporaryDirectory() as directory:
        info = inspect(workbook, Path(directory))
        cells = defaultdict(dict)
        with (Path(directory)/(workbook.stem + '.cells.jsonl')).open() as stream:
            for line in stream:
                c = json.loads(line)
                if c['sheet'] in SHEETS:
                    if 'formula' in c:
                        raise ValueError('auxiliary source formulas are unsupported')
                    col, number = re.fullmatch(r'([A-Z]+)([0-9]+)', c['cell']).groups()
                    cells[(c['sheet'], int(number))][col] = c['value']
        seen = set(); ledger=[]
        for row in rows:
            key=(row['source']['sheet'], row['source']['row'])
            if key in seen: raise ValueError('duplicate auxiliary source row: '+row['id'])
            seen.add(key)
            source = row['source']
            expected_cells = {column + str(key[1]) for column in cells.get(key, {})}
            if (source['sha256'] != info['sha256']
                    or source['workbook'] != workbook.name
                    or row['id'] != f'DIP:{key[0]}:{key[1]}'
                    or row['raw'] != cells.get(key)
                    or set(source['cells']) != expected_cells
                    or len(source['cells']) != len(set(source['cells']))):
                raise ValueError('auxiliary audit row differs from workbook: '+row['id'])
            ledger.append(row)
        if seen != set(cells):
            raise ValueError('auxiliary audit coverage differs from workbook')
    return ledger, info['sha256']

def profile(workbook, audit_path, output):
    rows, audit_hash = read_audit_rows(audit_path, _is_auxiliary)
    rows, source_hash = _verify_rows(workbook, rows)
    rule_rows = sum(row['kind'] in ('rule', 'eligibility_rule', 'set_member') for row in rows)
    by_sheet=defaultdict(Counter)
    def ledger_records():
      for row in rows:
        sheet=row['source']['sheet']; diagnostics=row.get('diagnostics',[])
        codes=Counter(d['code'] for d in diagnostics)
        # This is a classification ledger, not a lowering decision.
        decision='inventory_only'
        if sheet.startswith('五、不纳入'): decision='eligibility_requires_policy'
        elif sheet == '六、基层病种': decision='primary_care_requires_profile'
        elif sheet == '附表—结核耐药诊断': decision='dictionary_requires_binding'
        else: decision='auxiliary_requires_semantic_adapter'
        by_sheet[sheet][decision]+=1
        yield json.dumps({'id':row['id'],'source':row['source'],'decision':decision,
                          'diagnostic_codes':sorted(codes),'production_ready':False,
                          'source_row_sha256':hashlib.sha256(json.dumps(row['raw'],ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()}, ensure_ascii=False, sort_keys=True)
    ledger_hash, _ = write_jsonl(output,
                                 ledger_records())
    return {'status':'draft','production_ready':False,'source_sha256':source_hash,
            'audit_rows_sha256':audit_hash,'ledger_sha256':ledger_hash,
            'source_rows':len(rows),'rule_rows':rule_rows,
            'counts_by_sheet':{k:dict(v) for k,v in by_sheet.items()},
            'rule_counts_by_sheet':{sheet:sum(1 for row in rows
                                              if row['source']['sheet']==sheet and
                                              row['kind'] in ('rule', 'eligibility_rule', 'set_member'))
                                    for sheet in SHEETS if any(row['source']['sheet']==sheet for row in rows)},
            'unsupported_semantics':['burn_area','tumor_related_operations','tb_resistance','eligibility_exclusion','primary_care_scope'],
            'independent_golden_cases':0}

def main():
    p=argparse.ArgumentParser(); p.add_argument('workbook',type=Path); p.add_argument('audit_rows',type=Path); p.add_argument('--ledger',type=Path,required=True); p.add_argument('--output',type=Path,required=True); a=p.parse_args()
    report=profile(a.workbook,a.audit_rows,a.ledger); write_text(a.output, json.dumps(report,ensure_ascii=False,indent=2)+'\n'); print(json.dumps(report,ensure_ascii=False))
if __name__=='__main__': main()
