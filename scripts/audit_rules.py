"""Exhaustive source-row audit. Syntax success is not a production compilation."""
import argparse
import collections
import hashlib
import json
import re
from pathlib import Path
from rule_syntax import DRGParser, FIELDS, SyntaxFailure, dip_expression, symbols, typecheck
from workbook_publication import publication_guard

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'docs/rule-analysis'
DIP_COLUMNS = {
    '一、先期分组': {'D': ('DI', 'principal_diagnosis'), 'F': ('OP', 'principal_procedure')},
    '二、并项规则下的核心病种': {'C': ('DI', 'principal_diagnosis'), 'E': ('OP', 'principal_procedure'), 'G': ('OP', 'secondary_procedures')},
    '三、诊断辅助细分-烧伤类病种': {'C': ('DI', 'principal_diagnosis'), 'E': ('DI', 'secondary_diagnoses'), 'G': ('OP', 'principal_procedure'), 'I': ('OP', 'secondary_procedures')},
    '三、诊断辅助细分-肿瘤类病种': {'C': ('DI', 'principal_diagnosis'), 'E': ('DI', 'secondary_diagnoses'), 'G': ('OP', 'all_procedures')},
    '三、诊断辅助细分-结核类病种': {'C': ('DI', 'principal_diagnosis'), 'E': ('OP', 'principal_procedure')},
    '附表—结核耐药诊断': {'A': ('DI', 'principal_diagnosis')},
    '四、基础规则下的核心病种': {'C': ('DI', 'principal_diagnosis'), 'E': ('OP', 'principal_procedure')},
    '五、不纳入分组的主要诊断': {'A': ('DI', 'principal_diagnosis')},
    '五、不纳入分组的主要手术操作': {'A': ('OP', 'principal_procedure')},
    '六、基层病种': {'B': ('DI', 'principal_diagnosis'), 'D': ('OP', 'principal_procedure')},
}
ISSUES = {
 'E_PARSE': '源表达式无法按当前方言解析', 'E_TYPE': '操作数类型不匹配',
 'E_SET_REF': '引用集合不存在', 'E_PARENT_REF': '父分组不存在', 'E_PARENT_MISMATCH': 'DRG 的 MDC 与父 ADRG 不一致',
 'E_DUP_ID': '同作用域标识重复', 'E_PRIORITY': '同父级排序重复或非法', 'E_CC_REF': 'CC 排除表引用不存在',
 'E_ROW': '源行结构不符合 adapter', 'E_SET_TYPE': '集合类型与成员声明不一致',
 'E_MIXED_PRECEDENCE': '操作 + 与 | 混用，禁止推断优先级',
 'S_NO_EXCLUSION': '排除表的无标记已识别，免排除的业务语义待确认',
 'S_LITERAL_RULE': '源规则为数字常量，默认分支语义待确认',
 'S_PAIRED_DIAGNOSIS': '双重诊断编码表示已识别，匹配口径待确认',
 'S_EMPTY_RULE': '空规则是否默认分支尚待确认', 'S_SENTINEL': '占位组语义待确认',
 'S_LIST_MEMBERSHIP': '列表成员关系的量词及合并语义待确认', 'S_CC_EXCLUSION': 'CC/MCC 排除计算方向与条件待确认',
 'S_FIELD_MAPPING': '人口学变量映射和取值口径待确认', 'S_COUNT': 'length 的去重及计数口径待确认',
 'S_CODE_MATCH': '编码精确/层级匹配及字典版本待确认', 'S_RANGE': '编码范围须按固定字典展开',
 'S_BLANK_PROCEDURE': '空操作条件不能默认任意操作或无操作', 'S_RELATED_SCOPE': '相关操作是否含主要操作及量词待确认',
 'S_NOTE': '文字规则已保留，尚无经验证的语义适配器', 'S_ELIGIBILITY': '资格判定与先期覆盖关系待确认',
 'S_PRIMARY_CARE': '基层病种适用范围待确认', 'S_COMBINATION': '组合析取/合取的业务解释需审核',
 'W_NORMALIZED': '仅语法副本清理空白/换行，原值保留', 'W_DUP_MEMBER': '同集合成员重复，保留所有出处',
}


def load_rows(workbook):
    with publication_guard(DATA):
        current = json.loads((DATA / 'inventory.json').read_text(encoding='utf-8'))
        if sum(entry == workbook for entry in current) != 1:
            raise ValueError('stale workbook inventory; reload inventory.json before auditing')
        return _load_rows(workbook)


def _load_rows(workbook):
    rows = collections.defaultdict(dict)
    path = DATA / (Path(workbook['file']).stem + '.cells.jsonl')
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            c = json.loads(line)
            m = re.fullmatch(r'([A-Z]+)([0-9]+)', c['cell'])
            rows[(c['sheet'], int(m[2]))][m[1]] = c['value']
    return rows


def descendants(node, op):
    if isinstance(node, dict):
        if node.get('op') == op:
            yield node
        for v in node.values():
            yield from descendants(v, op)
    elif isinstance(node, list):
        for v in node:
            yield from descendants(v, op)


def audit_workbook(workbook):
    system = 'DRG' if any(s['name'] == 'MDC' for s in workbook['sheets']) else 'DIP'
    rows = load_rows(workbook)
    headers = {s['name']: s['header_row'] for s in workbook['sheets']}
    sets = collections.defaultdict(set)
    for (sheet, row), values in rows.items():
        if sheet == '集合' and row > headers[sheet]:
            sets[values.get('A')].add(values.get('D'))
    set_types = {k: next(iter(v)) if len(v) == 1 else 'conflict' for k, v in sets.items()}
    ids = {s: {v.get('A'): v for (ss, r), v in rows.items() if ss == s and r > headers[s]}
           for s in ('MDC', 'ADRG', 'DRG') if s in headers}
    exclusions = {v.get('A') for (s, r), v in rows.items() if s == '排除表' and r > headers[s]}
    duplicates = collections.defaultdict(list)
    priorities = collections.defaultdict(list)
    members = collections.defaultdict(list)
    records = []
    for (sheet, row), values in rows.items():
        record = {'id': f'{system}:{sheet}:{row}', 'system': system,
                  'source': {'workbook': workbook['file'], 'sha256': workbook['sha256'], 'sheet': sheet,
                             'row': row, 'cells': [f'{c}{row}' for c in values]},
                  'raw': values, 'kind': 'rule', 'source_id': None, 'required_fields': [],
                  'references': [], 'syntax_status': 'not_applicable', 'diagnostics': [], 'components': {}}
        records.append(record)
        def issue(code, col=None, detail=None):
            record['diagnostics'].append({'code': code, 'severity': 'error' if code.startswith('E_') else 'warning' if code.startswith('W_') else 'semantic_blocker',
                                          'cell': f'{col}{row}' if col else None, 'detail': detail or ISSUES[code]})
        if row <= headers[sheet]:
            record['kind'] = 'header' if row == headers[sheet] else 'title'
            continue
        if sheet == '一、先期分组' and values.get('B') == '序号':
            record['kind'] = 'section_header'
            continue
        if not any(str(v or '').strip() for v in values.values()):
            record['kind'] = 'blank'
            continue
        if system == 'DRG' and sheet in ids:
            record['source_id'] = values.get('A')
            duplicates[(sheet, values.get('A'))].append(record)
            parent = values.get('D') if sheet != 'MDC' else None
            order_col = {'MDC': 'D', 'ADRG': 'E', 'DRG': 'F'}[sheet]
            order = values.get(order_col)
            if not order or not re.fullmatch(r'[1-9][0-9]*', order):
                issue('E_PRIORITY', order_col)
            else:
                priorities[(sheet, parent, int(order))].append(record)
            if sheet in {'ADRG', 'DRG'}:
                parent_sheet = 'MDC' if sheet == 'ADRG' else 'ADRG'
                record['references'].append({'kind': parent_sheet, 'id': parent})
                if parent not in ids[parent_sheet]:
                    issue('E_PARENT_REF', 'D', f'{parent_sheet}: {parent}')
                if sheet == 'DRG':
                    record['references'].append({'kind': 'MDC', 'id': values.get('E')})
                    if values.get('E') not in ids['MDC']:
                        issue('E_PARENT_REF', 'E', f"MDC: {values.get('E')}")
                    if parent in ids['ADRG'] and ids['ADRG'][parent].get('D') != values.get('E'):
                        issue('E_PARENT_MISMATCH', 'E')
            if values.get('A') in {'000', '0000'}:
                issue('S_SENTINEL', 'A')
            source = values.get('C') or ''
            if not source.strip():
                issue('S_EMPTY_RULE', 'C')
                record['syntax_status'] = 'empty'
                continue
            try:
                ast = DRGParser(source).parse()
                record['components']['C'] = ast
                record['syntax_status'] = 'parsed'
                names = symbols(ast)
                if ast['op'] == 'source_boolean_literal':
                    issue('S_LITERAL_RULE', 'C')
                record['required_fields'] = sorted(FIELDS[x] for x in names if x in FIELDS)
                for name in sorted(names - FIELDS.keys() - {'CC', 'MCC'}):
                    record['references'].append({'kind': 'set', 'id': name})
                    if name not in sets:
                        issue('E_SET_REF', 'C', name)
                if not any(d['code'] == 'E_SET_REF' for d in record['diagnostics']):
                    try:
                        typecheck(ast, set_types)
                    except SyntaxFailure as error:
                        issue('E_TYPE', 'C', str(error))
                if names & {'QTZD', 'QTSS'}:
                    issue('S_LIST_MEMBERSHIP', 'C')
                if names & {'CC', 'MCC'}:
                    issue('S_CC_EXCLUSION', 'C')
                    record['required_fields'] = sorted(set(record['required_fields']) | {'principal_diagnosis', 'secondary_diagnoses'})
                if names & {'NL', 'XSRTL', 'XSRTZ', 'XB'}:
                    issue('S_FIELD_MAPPING', 'C')
                if list(descendants(ast, 'length')):
                    issue('S_COUNT', 'C')
                if '_x000D_' in source:
                    issue('W_NORMALIZED', 'C')
            except SyntaxFailure as error:
                issue('E_PARSE', 'C', str(error))
                record['syntax_status'] = 'rejected'
        elif system == 'DRG':
            record['kind'] = 'cc_entry' if sheet == 'CC' else 'set_member'
            record['syntax_status'] = 'structured'
            required = {'集合': ['A', 'B', 'C', 'D'], 'CC': ['A', 'B', 'C', 'D'], '排除表': ['A', 'B', 'C']}[sheet]
            if any(not values.get(k) for k in required):
                issue('E_ROW')
            if sheet == 'CC':
                record['source_id'] = values.get('A')
                duplicates[(sheet, values.get('A'))].append(record)
                record['references'] = [{'kind': 'exclusion_set', 'id': values.get('C')}]
                record['required_fields'] = ['principal_diagnosis', 'secondary_diagnoses']
                if values.get('C') == '无':
                    record['references'] = []
                    record['components']['C'] = {'op': 'no_exclusion_marker', 'value': '无'}
                    issue('S_NO_EXCLUSION', 'C')
                elif values.get('C') not in exclusions:
                    issue('E_CC_REF', 'C', values.get('C'))
                if values.get('D') not in {'CC', 'MCC'}:
                    issue('E_ROW', 'D')
                issue('S_CC_EXCLUSION', 'C')
            else:
                record['source_id'] = values.get('A')
                members[(sheet, values.get('A'), values.get('B'))].append(record)
                if sheet == '集合' and set_types.get(values.get('A')) not in {'DI', 'OP'}:
                    issue('E_SET_TYPE', 'D')
        else:
            record['syntax_status'] = 'parsed'
            cols = DIP_COLUMNS[sheet].copy()
            is_core = values.get('A') in {'XQ', 'BX', 'FZ', 'JC'}
            if is_core or sheet == '六、基层病种':
                id_col = 'B' if is_core else 'A'
                record['source_id'] = values.get(id_col)
                # Core numbering is global; primary-care numbering is independent.
                duplicates[('DIP_CORE' if is_core else sheet, values.get(id_col))].append(record)
                if not str(values.get(id_col, '')).isdigit():
                    issue('E_ROW', id_col)
            elif sheet.startswith('五、') or sheet.startswith('附表'):
                record['source_id'] = values.get('A')
                duplicates[(sheet, values.get('A'))].append(record)
                if sheet.startswith('附表'):
                    record['kind'] = 'set_member'
                else:
                    record['kind'] = 'eligibility_rule'
            else:
                issue('E_ROW')
            if sheet == '一、先期分组' and re.fullmatch(r'<\d+天', str(values.get('F', ''))):
                del cols['F']
                record['components']['F'] = {'op': 'lt', 'field': 'age_days', 'value': int(values['F'][1:-1])}
                weight = re.fullmatch(r'出生体重(\d+)-(\d+)克', str(values.get('G', '')))
                if weight:
                    record['components']['G'] = {'op': 'closed_interval', 'field': 'birth_weight', 'bounds': list(map(int, weight.groups()))}
                else:
                    issue('E_PARSE', 'G')
                record['required_fields'] += ['age_days', 'birth_weight', 'all_diagnoses']
            for col, (kind, field) in cols.items():
                source = values.get(col) or ''
                record['required_fields'].append(field)
                try:
                    component = dip_expression(source, kind)
                    record['components'][col] = component
                    if component['op'] == 'blank':
                        if kind == 'OP':
                            issue('S_BLANK_PROCEDURE', col)
                        else:
                            issue('E_ROW', col, 'missing diagnosis condition')
                    elif kind == 'DI':
                        issue('S_CODE_MATCH', col)
                    if list(descendants(component, 'paired_diagnosis')):
                        issue('S_PAIRED_DIAGNOSIS', col)
                    if list(descendants(component, 'range')):
                        issue('S_RANGE', col)
                    if list(descendants(component, 'conjunction')) or list(descendants(component, 'alternatives')):
                        issue('S_COMBINATION', col)
                    if field in {'secondary_procedures', 'all_procedures'} and source.strip():
                        issue('S_RELATED_SCOPE', col)
                except SyntaxFailure as error:
                    code = 'E_MIXED_PRECEDENCE' if 'mixed +' in str(error) else 'E_PARSE'
                    issue(code, col, str(error))
                    record['syntax_status'] = 'rejected'
            if sheet == '一、先期分组' and values.get('H'):
                note = values['H']
                record['components']['H'] = {'op': 'source_note', 'text': note}
                if '不限定为主要手术操作' in note:
                    record['required_fields'].append('all_procedures')
                if '不限定为主要诊断' in note:
                    record['required_fields'].append('all_diagnoses')
                issue('S_NOTE', 'H')
            if '结核类' in sheet:
                record['required_fields'] += ['principal_diagnosis', 'secondary_diagnoses']
                record['references'].append({'kind': 'sheet', 'id': '附表—结核耐药诊断'})
                record['components']['resistance'] = {'value': values.get('G'), 'explanation': values.get('H')}
                issue('S_NOTE', 'H')
            if sheet == '五、不纳入分组的主要手术操作':
                note = values.get('C', '')
                action = {'按保守治疗入组': 'conservative_view', '不可作为主要手术操作': 'invalid_principal_procedure'}.get(note)
                if action is None and note.endswith('作为主要诊断，可作为主要手术操作'):
                    action = 'conditional_principal_procedure'
                    condition = note[:-len('作为主要诊断，可作为主要手术操作')]
                    record['required_fields'].append('principal_diagnosis')
                    try:
                        record['components']['C_condition'] = dip_expression(condition, 'DI')
                        issue('S_RANGE', 'C')
                    except SyntaxFailure as error:
                        issue('E_PARSE', 'C', str(error))
                record['components']['C'] = {'op': 'proposed_action', 'action': action, 'source_text': note}
                if action is None:
                    issue('S_NOTE', 'C')
                issue('S_ELIGIBILITY', 'C')
            if sheet == '五、不纳入分组的主要诊断':
                issue('S_ELIGIBILITY', 'A')
            if sheet == '六、基层病种':
                issue('S_PRIMARY_CARE')
            record['required_fields'] = sorted(set(record['required_fields']))
    for key, group in duplicates.items():
        if len(group) > 1:
            for record in group:
                record['diagnostics'].append({'code': 'E_DUP_ID', 'severity': 'error', 'cell': None, 'detail': str(key)})
    for key, group in priorities.items():
        if len(group) > 1:
            for record in group:
                record['diagnostics'].append({'code': 'E_PRIORITY', 'severity': 'error', 'cell': None, 'detail': str(key)})
    for key, group in members.items():
        if len(group) > 1:
            for record in group:
                record['diagnostics'].append({'code': 'W_DUP_MEMBER', 'severity': 'warning', 'cell': None, 'detail': str(key)})
    for record in records:
        record['semantic_status'] = 'not_applicable' if record['kind'] in {'header', 'title', 'section_header', 'blank'} else 'unverified'
        record['production_ready'] = False
    return records


def run(out):
    with publication_guard(DATA):
        return _run(out)


def _run(out):
    workbooks = json.loads((DATA / 'inventory.json').read_text())
    for w in workbooks:
        actual = hashlib.sha256((ROOT / 'docs' / w['file']).read_bytes()).hexdigest()
        if actual != w['sha256']:
            raise ValueError(f"stale extraction: {w['file']}; rerun inspect_workbooks.py")
    records = [r for w in workbooks for r in audit_workbook(w)]
    out.mkdir(parents=True, exist_ok=True)
    with (out / 'rows.jsonl').open('w') as f, (out / 'diagnostics.jsonl').open('w') as d:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False, separators=(',', ':')) + '\n')
            for issue in r['diagnostics']:
                d.write(json.dumps({'record_id': r['id'], 'source': r['source'], **issue}, ensure_ascii=False, separators=(',', ':')) + '\n')
    codes = collections.Counter(d['code'] for r in records for d in r['diagnostics'])
    summary = {'audit_version': '0.1.0', 'source_rows': len(records), 'production_ready': False,
               'global_blockers': ['execution_semantics_unverified', 'code_dictionary_unpinned', 'golden_cases_missing', 'redistribution_terms_unresolved'],
               'diagnostic_counts': dict(sorted(codes.items())), 'sheets': []}
    for w in workbooks:
        for s in w['sheets']:
            group = [r for r in records if r['source']['workbook'] == w['file'] and r['source']['sheet'] == s['name']]
            assert len(group) == s['nonempty_rows'], s['name']
            summary['sheets'].append({'name': s['name'], 'rows': len(group), 'kinds': dict(collections.Counter(r['kind'] for r in group)),
                                      'syntax': dict(collections.Counter(r['syntax_status'] for r in group)),
                                      'error_rows': sum(any(d['severity'] == 'error' for d in r['diagnostics']) for r in group)})
    (out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')
    lines = ['# 逐行规则审计与编译诊断', '',
             '本报告是静态语法、引用和结构审计，不是经认证的业务编译结果。每个非空源行都有记录；标题、表头、二次表头与规则分开。', '',
             f"共 {len(records):,} 个源行；所有规则的业务语义仍为 unverified，生产发布闸门关闭。", '',
             '## Sheet 覆盖', '', '| Sheet | 源行 | 行类别 | 语法状态 | 有错误的行 |', '|---|---:|---|---|---:|']
    for s in summary['sheets']:
        lines.append(f"| {s['name']} | {s['rows']} | {s['kinds']} | {s['syntax']} | {s['error_rows']} |")
    lines += ['', '## 诊断汇总', '', '| 代码 | 次数 | 含义 | 首个来源 |', '|---|---:|---|---|']
    for code, count in sorted(codes.items()):
        example = next(r for r in records if any(d['code'] == code for d in r['diagnostics']))
        issue = next(d for d in example['diagnostics'] if d['code'] == code)
        lines.append(f"| {code} | {count} | {ISSUES[code]} | {example['source']['sheet']}!{issue['cell'] or example['source']['row']} |")
    lines += ['', '## 使用与限制', '',
              '- `rows.jsonl`：完整原始行、类型、字段依赖、引用、语法 AST/组件、诊断与坐标。行 ID 仅用于此源快照，不能当正式分组编码。',
              '- `diagnostics.jsonl`：逐条诊断，E 为结构/语法错误，S 为业务语义阻断，W 为保留信息。错误计数不是病例失败数。',
              '- 同级排序、父子关系、集合存在性、CC 排除引用均静态检查；语法 AST 是审计格式，不是生产 IR。',
              '- DIP 混合 +/| 不猜优先级；诊断尾随 +/* 保留；先期二次表头与天龄/体重单独解析。',
              '- 字典合法性、临床含义、所有候选重叠和官方顺序没有被此脚本证明；不能因没有 E 级错误就发布。',
              '- 重建：`python3 scripts/inspect_workbooks.py`，然后 `python3 scripts/audit_rules.py`。',
              '- `python3 scripts/audit_rules.py --require-production-ready` 会在发布阻断存在时返回非零；普通审计成功只表示报告生成成功。', '']
    (out / 'README.md').write_text('\n'.join(lines))
    print(json.dumps({'rows': len(records), 'diagnostics': codes, 'production_ready': False}, ensure_ascii=False))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=DATA / 'audit')
    parser.add_argument('--require-production-ready', action='store_true')
    args = parser.parse_args()
    result = run(args.output)
    if args.require_production_ready and not result['production_ready']:
        raise SystemExit(2)
