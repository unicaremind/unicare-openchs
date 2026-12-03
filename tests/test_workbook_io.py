"""Bound source archives before parsing; source semantics stay unchanged."""
import io
import os
import json
import signal
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from workbook_io import BoundedWorkbook, read_snapshot, bounded_text, inventory_output
from inspect_workbooks import inspect, inspect_batch, inspect_isolated, main


def archive(entries):
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', UserWarning)
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as stream:
            for name, data in entries:
                stream.writestr(name, data)
    return buffer.getvalue()


class WorkbookIOTests(unittest.TestCase):
    def test_inventory_stream_closes_and_cleans_up_before_publication_failures(self):
        real_temporary = tempfile.NamedTemporaryFile
        for stage in ('success', 'body', 'budget', 'encoding', 'close', 'replace'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as directory:
                destination = Path(directory)/'inventory.jsonl'
                destination.write_bytes(b'previous')
                created = []
                def temporary(*args, **kwargs):
                    stream = real_temporary(*args, **kwargs)
                    created.append((stream, stream.fileno()))
                    return stream
                def publish():
                    with inventory_output(destination) as writer:
                        if stage == 'body':
                            writer.write('partial')
                            raise RuntimeError('body failed')
                        if stage == 'encoding':
                            writer.write('\ud800')
                        elif stage == 'close':
                            # A flush/close can fail after the OS descriptor
                            # has already closed; never publish that stream.
                            stream = created[0][0]
                            close = stream.close
                            def fail_close():
                                close()
                                raise OSError('close failed')
                            stream.close = fail_close
                            writer.write('new')
                        else:
                            writer.write('new')
                with patch('workbook_io.tempfile.NamedTemporaryFile', side_effect=temporary):
                    if stage == 'success':
                        publish()
                    elif stage == 'budget':
                        with patch('workbook_io.MAX_INVENTORY_BYTES', 1), self.assertRaises(ValueError):
                            publish()
                    elif stage == 'replace':
                        with patch('workbook_io.Path.replace', side_effect=OSError('replace failed')), \
                             self.assertRaisesRegex(OSError, 'replace failed'):
                            publish()
                    else:
                        expected = {'body': RuntimeError, 'encoding': UnicodeEncodeError, 'close': OSError}[stage]
                        with self.assertRaises(expected):
                            publish()
                self.assertEqual(destination.read_bytes(), b'new' if stage == 'success' else b'previous')
                self.assertEqual(list(Path(directory).glob('.xlsx-inventory-*')), [])
                self.assertEqual(len(created), 1)
                stream, descriptor = created[0]
                self.assertTrue(stream.closed)
                with self.assertRaises(OSError):
                    os.fstat(descriptor)

    def test_archive_limits_and_paths(self):
        for entries, limit, value in [([('a.xml', '<a/>'), ('b.xml', '<b/>')], 'MAX_ENTRIES', 1),
                                       ([('a.xml', 'x'*200)], 'MAX_MEMBER_BYTES', 100),
                                       ([('a.xml', 'x'*60), ('b.xml', 'x'*60)], 'MAX_EXPANDED_BYTES', 100)]:
            with self.subTest(limit=limit), patch('workbook_io.'+limit, value):
                with self.assertRaisesRegex(ValueError, 'resource limit'):
                    BoundedWorkbook(archive(entries))
        for names in [('a.xml', 'a.xml'), ('../a.xml',), ('/a.xml',), ('a/../b.xml',), ('a\\b.xml',)]:
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, 'member path'):
                BoundedWorkbook(archive([(name, '<a/>') for name in names]))

    def test_xml_limits_dtd_and_utf16(self):
        for xml, limit, value in [('<a><b><c/></b></a>', 'MAX_XML_DEPTH', 2),
                                  ('<a><b/><b/></a>', 'MAX_XML_NODES', 2),
                                  ('<a>'+'x'*11+'</a>', 'MAX_XML_TEXT', 10),
                                  ('<a key="'+'x'*11+'"/>', 'MAX_XML_TEXT', 10)]:
            with self.subTest(limit=limit), patch('workbook_io.'+limit, value):
                with BoundedWorkbook(archive([('a.xml', xml)])) as workbook:
                    with self.assertRaisesRegex(ValueError, 'resource limit'):
                        workbook.xml('a.xml')
        dtd = '<!DOCTYPE a [<!ENTITY x "expanded">]><a>&x;</a>'
        for encoding in ('utf-8', 'utf-16'):
            with self.subTest(encoding=encoding), BoundedWorkbook(archive([('a.xml', dtd.encode(encoding))])) as workbook:
                with self.assertRaisesRegex(ValueError, 'DTDs'):
                    workbook.xml('a.xml')

    def test_decoding_and_node_budgets_cover_all_reads(self):
        with BoundedWorkbook(archive([('a.xml', '<a/>')])) as workbook:
            with patch('workbook_io.MAX_EXPANDED_BYTES', 6):
                workbook.xml('a.xml')
                with self.assertRaisesRegex(ValueError, 'decoded bytes'):
                    workbook.xml('a.xml')
        with BoundedWorkbook(archive([('a.xml', '<a/>'), ('b.xml', '<b/>')])) as workbook:
            with patch('workbook_io.MAX_XML_NODES', 1):
                workbook.xml('a.xml')
                with self.assertRaisesRegex(ValueError, 'XML structure'):
                    workbook.xml('b.xml')

    def test_snapshot_limits_and_no_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'input.xlsx'
            path.write_bytes(b'12345')
            with patch('workbook_io.MAX_ARCHIVE_BYTES', 4), self.assertRaisesRegex(ValueError, 'archive bytes'):
                read_snapshot(path)
            link = path.with_name('link.xlsx')
            link.symlink_to(path)
            with self.assertRaisesRegex(ValueError, 'symlinks'):
                read_snapshot(link)

    def test_source_inventory_matches_saved_official_workbooks(self):
        expected = json.loads((ROOT/'docs/rule-analysis/inventory.json').read_text())
        with tempfile.TemporaryDirectory() as directory:
            reports = inspect_batch([ROOT/'docs'/report['file'] for report in expected], Path(directory))
            self.assertEqual(reports, expected)
            counts = inspect_isolated([ROOT/'docs'/report['file'] for report in expected], Path(directory))
            self.assertEqual([entry['file'] for entry in counts], [entry['file'] for entry in expected])
            for artifact in Path(directory).iterdir():
                with self.subTest(artifact=artifact.name):
                    self.assertEqual(artifact.read_bytes(), (ROOT/'docs/rule-analysis'/artifact.name).read_bytes())

    def test_external_workbook_relationship_rejected(self):
        xml = '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets/></workbook>'
        rel = '<Relationships><Relationship Id="r1" Target="https://example.invalid/a" TargetMode="External"/></Relationships>'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'input.xlsx'
            path.write_bytes(archive([('xl/workbook.xml', xml), ('xl/_rels/workbook.xml.rels', rel)]))
            with self.assertRaisesRegex(ValueError, 'external workbook'):
                inspect(path, Path(directory))

    def test_rich_text_fragments_share_one_size_budget(self):
        with patch('workbook_io.MAX_XML_TEXT', 10):
            self.assertEqual(bounded_text(['abc', 'def']), 'abcdef')
            with self.assertRaisesRegex(ValueError, 'cell or shared string'):
                bounded_text(['abc', 'def', 'ghi', 'jkl'])

    def test_shared_string_output_amplification_and_report_budget(self):
        namespace = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        workbook = (f'<workbook xmlns="{namespace}" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="ADRG" r:id="r1"/></sheets></workbook>')
        relations = '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>'
        shared = f'<sst xmlns="{namespace}"><si><t>{"诊断" * 50}</t></si></sst>'
        rows = ''.join(f'<row r="{i}"><c r="A{i}" t="s"><v>0</v></c></row>' for i in range(1, 5))
        sheet = f'<worksheet xmlns="{namespace}"><sheetData>{rows}</sheetData></worksheet>'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'input.xlsx'
            path.write_bytes(archive([('xl/workbook.xml', workbook),
                                      ('xl/_rels/workbook.xml.rels', relations),
                                      ('xl/sharedStrings.xml', shared),
                                      ('xl/worksheets/sheet1.xml', sheet)]))
            report = inspect(path, path.parent)
            output = path.with_name('input.cells.jsonl')
            original = output.read_bytes()
            report_bytes = (json.dumps(report, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            exact_budget = len(original) + len(report_bytes)
            with patch('workbook_io.MAX_INVENTORY_BYTES', exact_budget):
                self.assertEqual(inspect(path, path.parent), report)
                self.assertEqual(output.read_bytes(), original)
            # Fail during repeated string expansion, then after all cell rows
            # while accounting the report; neither failure may publish output.
            for budget in (len(original.splitlines(keepends=True)[0]) + 1, exact_budget - 1):
                with self.subTest(budget=budget), patch('workbook_io.MAX_INVENTORY_BYTES', budget):
                    output.write_bytes(b'previous evidence\n')
                    with self.assertRaisesRegex(ValueError, 'inventory bytes'):
                        inspect(path, path.parent)
                    self.assertEqual(output.read_bytes(), b'previous evidence\n')
                    self.assertEqual(list(path.parent.glob('.xlsx-inventory-*')), [])

    def test_late_xml_failure_does_not_publish_partial_inventory(self):
        xml = ('<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
               'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
               '<sheets><sheet name="MDC" r:id="r1"/></sheets></workbook>')
        rel = '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'input.xlsx'
            path.write_bytes(archive([('xl/workbook.xml', xml), ('xl/_rels/workbook.xml.rels', rel),
                                      ('xl/worksheets/sheet1.xml', '<!DOCTYPE sheet><sheet/>')]))
            output = path.with_name('input.cells.jsonl')
            output.write_bytes(b'previous evidence\n')
            with self.assertRaisesRegex(ValueError, 'DTDs'):
                inspect(path, path.parent)
            self.assertEqual(output.read_bytes(), b'previous evidence\n')
            self.assertEqual(list(path.parent.glob('.xlsx-inventory-*')), [])


class WorkbookBatchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.docs = self.root/'docs'
        self.docs.mkdir()
        self.out = self.docs/'rule-analysis'
        self.out.mkdir()
        ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        workbook = (f'<workbook xmlns="{ns}" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="ADRG" r:id="r1"/></sheets></workbook>')
        relations = '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>'
        sheet = (f'<worksheet xmlns="{ns}"><sheetData><row r="1">'
                 '<c r="A1" t="inlineStr"><is><t>诊断|名称</t></is></c></row></sheetData></worksheet>')
        self.paths = [self.docs/'a.xlsx', self.docs/'b.xlsx']
        for path in self.paths:
            path.write_bytes(archive([('xl/workbook.xml', workbook),
                                      ('xl/_rels/workbook.xml.rels', relations),
                                      ('xl/worksheets/sheet1.xml', sheet)]))
        self.previous = {name: b'previous evidence\n' for name in
                         ('a.cells.jsonl', 'b.cells.jsonl', 'inventory.json', 'README.md', 'unrelated.txt')}
        self.restore_previous()

    def restore_previous(self):
        for name, data in self.previous.items():
            (self.out/name).write_bytes(data)

    def assert_previous(self):
        self.assertEqual({path.name: path.read_bytes() for path in self.out.iterdir()}, self.previous)

    def test_batch_budget_includes_cells_json_and_markdown(self):
        inspect_batch(self.paths, self.out)
        artifacts = {path.name: path.read_bytes() for path in self.out.iterdir() if path.name != 'unrelated.txt'}
        cells = len(artifacts['a.cells.jsonl']) + len(artifacts['b.cells.jsonl'])
        total = sum(map(len, artifacts.values()))
        with patch('workbook_io.MAX_BATCH_BYTES', total):
            inspect_batch(self.paths, self.out)
            for name, data in artifacts.items():
                self.assertEqual((self.out/name).read_bytes(), data)
        for budget in (cells - 1, cells + len(artifacts['inventory.json']) - 1, total - 1):
            with self.subTest(budget=budget), patch('workbook_io.MAX_BATCH_BYTES', budget):
                self.restore_previous()
                with self.assertRaisesRegex(ValueError, 'batch output bytes'):
                    inspect_batch(self.paths, self.out)
                self.assert_previous()

    def test_later_workbook_failure_preserves_entire_batch(self):
        self.paths[1].write_bytes(b'broken ZIP')
        with self.assertRaises(zipfile.BadZipFile):
            inspect_batch(self.paths, self.out)
        self.assert_previous()

    def test_isolated_worker_cli_and_failure_cleanup(self):
        with patch('inspect_workbooks.ROOT', self.root), patch('builtins.print') as output:
            main()
        self.assertEqual(len(json.loads(output.call_args.args[0])), 2)
        self.restore_previous()
        with patch('inspect_workbooks.MAX_WORKER_WALL_SECONDS', 0.001):
            with self.assertRaisesRegex(RuntimeError, 'wall-clock limit'):
                inspect_isolated(self.paths, self.out)
        self.assert_previous()
        self.paths[1].write_bytes(b'broken ZIP')
        with self.assertRaisesRegex(RuntimeError, 'batch not published'):
            inspect_isolated(self.paths, self.out)
        self.assert_previous()

    def test_kernel_enforces_worker_memory_and_cpu_limits(self):
        prefix = ('import sys; sys.path.insert(0, ' + repr(str(ROOT/'scripts')) + '); '
                  'from inspect_workbooks import apply_worker_limits; ')
        memory = prefix + ('apply_worker_limits(64*1024*1024, 5)\n'
                           'try:\n data = bytearray(128*1024*1024)\n'
                           'except MemoryError:\n sys.exit(42)\n')
        result = subprocess.run([sys.executable, '-c', memory], timeout=10, capture_output=True)
        self.assertEqual(result.returncode, 42, result.stderr)
        cpu = prefix + 'apply_worker_limits(128*1024*1024, 1)\nwhile True: pass\n'
        result = subprocess.run([sys.executable, '-c', cpu], timeout=10, capture_output=True)
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stderr)

    def test_count_collision_and_empty_inputs_fail_before_inspection(self):
        cases = [([], 'at least one'), ([self.paths[0], self.paths[0]], 'duplicate')]
        for paths, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                inspect_batch(paths, self.out)
            self.assert_previous()
        with patch('inspect_workbooks.MAX_BATCH_WORKBOOKS', 1), patch('inspect_workbooks.inspect') as call:
            with self.assertRaisesRegex(ValueError, 'batch workbook count'):
                inspect_batch(iter(self.paths), self.out)
            call.assert_not_called()
        self.assert_previous()
