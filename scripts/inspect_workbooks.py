"""Lossless value/formula inventory of supplied XLSX files; standard library only."""
import hashlib
import json
import posixpath
import subprocess
import sys
from itertools import chain
from pathlib import Path
from bounded_json import bounded_json_loads
from workbook_io import (BoundedWorkbook, read_snapshot, bounded_text, inventory_output,
                         BatchBudget, write_batch_text, MAX_BATCH_WORKBOOKS)
from workbook_publication import (publish_batch, recover_publication, batch_directory,
                                  publication_guard, cleanup_temporary)

ROOT = Path(__file__).resolve().parents[1]
MAX_WORKER_MEMORY = 1024 * 1024 * 1024
MAX_WORKER_CPU_SECONDS = 60
MAX_WORKER_WALL_SECONDS = 120
MAX_SOURCE_REPORT_BYTES = 4 * 1024 * 1024
NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
RID = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
HEADERS = {'MDC': 2, 'ADRG': 1, 'DRG': 1, '集合': 1, 'CC': 1, '排除表': 1,
           '一、先期分组': 3, '二、并项规则下的核心病种': 2,
           '三、诊断辅助细分-烧伤类病种': 3, '三、诊断辅助细分-肿瘤类病种': 2,
           '三、诊断辅助细分-结核类病种': 2, '附表—结核耐药诊断': 2,
           '四、基础规则下的核心病种': 2, '五、不纳入分组的主要诊断': 3,
           '五、不纳入分组的主要手术操作': 2, '六、基层病种': 2}


def inspect(path, out, *, batch_budget=None):
    snapshot = read_snapshot(path)
    report = {'file': path.name, 'sha256': hashlib.sha256(snapshot).hexdigest(), 'sheets': []}
    with BoundedWorkbook(snapshot) as z:
        strings = []
        if 'xl/sharedStrings.xml' in z.names:
            strings = [bounded_text(t.text or '' for t in x.findall('.//s:t', NS))
                       for x in z.xml('xl/sharedStrings.xml').findall('s:si', NS)]
        workbook = z.xml('xl/workbook.xml')
        report['defined_names'] = [dict(x.attrib, text=x.text) for x in workbook.findall('s:definedNames/s:definedName', NS)]
        relations = {}
        for relation in z.xml('xl/_rels/workbook.xml.rels'):
            if relation.attrib.get('TargetMode', 'Internal') != 'Internal':
                raise ValueError('external workbook relationships are unsupported')
            identifier = relation.attrib['Id']
            if identifier in relations:
                raise ValueError('duplicate workbook relationship')
            relations[identifier] = relation.attrib['Target']
        with inventory_output(out / (path.stem + '.cells.jsonl'), batch_budget) as stream:
            for sheet in workbook.find('s:sheets', NS):
                name = sheet.attrib['name']
                target = relations[sheet.attrib[RID]]
                target = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target)
                if target not in z.names or not target.startswith('xl/'):
                    raise ValueError('invalid workbook sheet relationship target')
                xml = z.xml(target)
                info = {'name': name, 'state': sheet.attrib.get('state', 'visible'), 'header_row': HEADERS[name],
                        'fields': [], 'nonempty_rows': 0, 'data_rows': 0, 'cells': 0, 'formulas': 0,
                        'merged_ranges': [x.attrib['ref'] for x in xml.findall('s:mergeCells/s:mergeCell', NS)]}
                for row in xml.findall('s:sheetData/s:row', NS):
                    populated = False
                    for cell in row.findall('s:c', NS):
                        value = cell.find('s:v', NS)
                        value = value.text if value is not None else None
                        kind = cell.attrib.get('t', 'n')
                        if kind == 's' and value is not None:
                            if not value.isascii() or not value.isdigit() or int(value) >= len(strings):
                                raise ValueError('invalid workbook shared string index')
                            value = strings[int(value)]
                        elif kind == 'inlineStr':
                            value = bounded_text(t.text or '' for t in cell.findall('.//s:t', NS))
                        formula = cell.find('s:f', NS)
                        if value is None and formula is None:
                            continue
                        populated = True
                        record = {'sheet': name, 'cell': cell.attrib['r'], 'type': kind, 'value': value}
                        if formula is not None:
                            record['formula'] = formula.text
                            record['formula_attributes'] = formula.attrib
                            info['formulas'] += 1
                        stream.write(json.dumps(record, ensure_ascii=False) + '\n')
                        info['cells'] += 1
                        if int(row.attrib['r']) == HEADERS[name]:
                            info['fields'].append({'cell': cell.attrib['r'], 'name': value})
                    if populated:
                        info['nonempty_rows'] += 1
                        info['data_rows'] += int(int(row.attrib['r']) > HEADERS[name])
                report['sheets'].append(info)
            stream.account_report(report)
    return report


def markdown_chunks(reports):
    lines = ['# Excel 全量解析清单', '', '由 `python3 scripts/inspect_workbooks.py` 生成。数据行是表头后的非空行，包含说明行，不代表病种数。', '',
             'JSONL 保留每个有值或公式的单元格坐标、原始类型、解码文本、公式及缓存值；合并区域和字段见 inventory.json。未执行公式，也未推断业务语义。', '']
    yield '\n'.join(lines) + '\n'
    for report in reports:
        yield '\n'.join([f"## {report['file']}", '', f"SHA-256：`{report['sha256']}`", '', '| Sheet | 数据行 | 单元格 | Excel 公式 | 字段（原表顺序） |', '|---|---:|---:|---:|---|']) + '\n'
        for s in report['sheets']:
            fields = '；'.join(f"{f['cell']} {f['name']}".replace('\n', ' ').replace('|', '\\|') for f in s['fields'])
            yield f"| {s['name']} | {s['data_rows']} | {s['cells']} | {s['formulas']} | {fields} |\n"
        yield '\n'


def select_inputs(paths):
    selected, names = [], set()
    for path in paths:
        if len(selected) >= MAX_BATCH_WORKBOOKS:
            raise ValueError('workbook resource limit exceeded: batch workbook count')
        name = path.stem + '.cells.jsonl'
        if name in names:
            raise ValueError('duplicate workbook output name')
        selected.append(path)
        names.add(name)
    if not selected:
        raise ValueError('workbook batch requires at least one input')
    return sorted(selected), names


def generate_batch(selected, staged):
    # A worker must keep its own lease if its supervising parent exits.
    with publication_guard(staged):
        return _generate_batch(selected, staged)


def _generate_batch(selected, staged):
    budget = BatchBudget()
    reports = [inspect(path, staged, batch_budget=budget) for path in selected]
    write_batch_text(staged / 'inventory.json',
                     chain(json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(reports), ['\n']), budget)
    write_batch_text(staged / 'README.md', markdown_chunks(reports), budget)
    return reports


def inspect_batch(paths, out):
    """In-process library entry; only byte/structure budgets apply here."""
    selected, names = select_inputs(paths)
    out.mkdir(parents=True, exist_ok=True)
    recover_publication(out, allow_legacy=True)
    with batch_directory(out) as staged:
        reports = generate_batch(selected, staged)
        publish_batch(staged, out, names)
    return reports


def apply_worker_limits(memory_bytes, cpu_seconds):
    import resource
    for limit, requested in ((resource.RLIMIT_AS, memory_bytes),
                             (resource.RLIMIT_CPU, cpu_seconds)):
        if requested <= 0:
            raise ValueError('worker resource limits must be positive')
        soft, hard = resource.getrlimit(limit)
        ceilings = [requested] + [value for value in (soft, hard) if value != resource.RLIM_INFINITY]
        bound = min(ceilings)
        resource.setrlimit(limit, (bound, bound))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def summary(reports):
    return [{'file': r['file'], 'sheets': len(r['sheets']),
             'cells': sum(s['cells'] for s in r['sheets'])} for r in reports]


def inspect_isolated(paths, out):
    """CLI worker may only generate staged artifacts; parent alone publishes."""
    if not sys.platform.startswith('linux'):
        raise RuntimeError('isolated workbook inspection requires Linux resource limits')
    selected, names = select_inputs(paths)
    out.mkdir(parents=True, exist_ok=True)
    recover_publication(out, allow_legacy=True)
    with batch_directory(out) as staged:
        command = [sys.executable, str(Path(__file__).resolve()), '--worker', str(staged.resolve()),
                   str(MAX_WORKER_MEMORY), str(MAX_WORKER_CPU_SECONDS)]
        command.extend(str(path.absolute()) for path in selected)
        try:
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=MAX_WORKER_WALL_SECONDS, check=False)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError('workbook worker exceeded wall-clock limit') from error
        if result.returncode != 0:
            raise RuntimeError(f'workbook worker failed (exit {result.returncode}); batch not published')
        # The trusted worker emits only a small count summary, never cell values.
        if len(result.stdout) > 64 * 1024:
            raise ValueError('invalid workbook worker summary size')
        counts = json.loads(result.stdout)
        publish_batch(staged, out, names)
    return counts


def inspect_source_isolated(workbook, out):
    """Extract one source in the limited worker, returning its verified report.

    Callers must provide a private directory for their extraction artifacts.
    Their subsequent audit-row processing is outside the worker's limits.
    """
    inspect_isolated([workbook], out)
    with (out / 'inventory.json').open('rb') as stream:
        data = stream.read(MAX_SOURCE_REPORT_BYTES + 1)
    if len(data) > MAX_SOURCE_REPORT_BYTES:
        raise ValueError('workbook resource limit exceeded: source report bytes')
    reports = bounded_json_loads(data, source='isolated workbook inventory')
    if (not isinstance(reports, list) or len(reports) != 1 or not isinstance(reports[0], dict)
            or reports[0].get('file') != workbook.name):
        raise ValueError('isolated workbook inventory identity mismatch')
    digest = reports[0].get('sha256')
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('invalid isolated workbook inventory hash')
    return reports[0]


def main(*, recover_only=False, cleanup_only=False):
    out = ROOT / 'docs/rule-analysis'
    if cleanup_only:
        print(json.dumps(cleanup_temporary(out)))
        return
    if recover_only:
        print(json.dumps({'recovered': recover_publication(out)}))
        return
    print(json.dumps(inspect_isolated((ROOT / 'docs').glob('*.xlsx'), out)))


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        try:
            apply_worker_limits(int(sys.argv[3]), int(sys.argv[4]))
            selected, _ = select_inputs(Path(path) for path in sys.argv[5:])
            print(json.dumps(summary(generate_batch(selected, Path(sys.argv[2])))))
        except Exception:
            # Avoid serializing source-controlled strings or large tracebacks.
            sys.exit(1)
    elif sys.argv[1:] == ['--recover-publication']:
        main(recover_only=True)
    elif sys.argv[1:] == ['--cleanup-temporary']:
        main(cleanup_only=True)
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit('usage: inspect_workbooks.py [--recover-publication | --cleanup-temporary]')
