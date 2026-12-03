"""Audit DIP exclusion rows without deciding their business effect."""
import copy
import hashlib
import json
from rule_syntax import dip_expression, SyntaxFailure
SHEETS={'五、不纳入分组的主要诊断':'principal_diagnosis','五、不纳入分组的主要手术操作':'principal_procedure'}
def compile_eligibility(row):
    if row['system']!='DIP' or row['kind']!='eligibility_rule':return None
    sheet=row['source']['sheet']
    code=str(row['raw'].get('A','')).strip()
    result = {'id': row['id'], 'source': copy.deepcopy(row['source']),
              'decision': 'not_lowered', 'production_ready': False,
              'code': code, 'field': SHEETS.get(sheet),
              'match_policy': 'unresolved_exact_or_descendant',
              'action_policy': 'unresolved', 'raw': copy.deepcopy(row['raw']),
              'source_row_sha256': hashlib.sha256(json.dumps(
                  row['raw'], ensure_ascii=False, sort_keys=True,
                  separators=(',', ':')).encode('utf-8')).hexdigest()}
    def reject(reason):
        result['reason_code'] = reason
        return result
    if sheet not in SHEETS:
        return reject('E_DIP_ELIGIBILITY_SHEET')
    allowed = set('AB' if SHEETS[sheet] == 'principal_diagnosis' else 'ABC')
    if any(key not in allowed and str(value).strip() for key, value in row['raw'].items()):
        return reject('E_DIP_ELIGIBILITY_SHAPE')
    try: expr=dip_expression(code,'DI' if sheet.endswith('诊断') else 'OP')
    except SyntaxFailure:
        return reject('E_DIP_ELIGIBILITY_EXPRESSION')
    if expr['op'] != 'code':
        return reject('S_DIP_ELIGIBILITY_EXPRESSION')
    if SHEETS[sheet] == 'principal_diagnosis' and code.endswith(('+', '*')):
        return reject('S_DIP_PAIRED_DIAGNOSIS')
    result.update(decision='candidate', reason_code='S_ELIGIBILITY')
    return result
