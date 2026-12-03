"""Bounded XLSX snapshots and XML trees, without executing workbook content."""
import io
import json
from contextlib import contextmanager
import os
from pathlib import Path
import posixpath
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile

MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_ENTRIES = 1024
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_EXPANDED_BYTES = 128 * 1024 * 1024
MAX_XML_DEPTH = 64
MAX_XML_NODES = 3_000_000
MAX_XML_TEXT = 1024 * 1024
MAX_INVENTORY_BYTES = 128 * 1024 * 1024
MAX_BATCH_BYTES = 256 * 1024 * 1024
MAX_BATCH_WORKBOOKS = 32


class BatchBudget:
    def __init__(self):
        self.used = 0

    def consume(self, data):
        if self.used + len(data) > MAX_BATCH_BYTES:
            raise ValueError('workbook resource limit exceeded: batch output bytes')
        self.used += len(data)


def write_batch_text(destination, chunks, budget):
    """Write only to the batch staging directory; charge actual UTF-8 bytes."""
    with destination.open('wb') as stream:
        for chunk in chunks:
            data = chunk.encode('utf-8')
            budget.consume(data)
            stream.write(data)


class InventoryWriter:
    """One UTF-8 byte budget for cell records and the workbook report."""
    def __init__(self, stream, batch_budget=None):
        self.stream = stream
        self.bytes_written = 0
        self.batch_budget = batch_budget

    def account(self, text):
        data = text.encode('utf-8')
        if self.bytes_written + len(data) > MAX_INVENTORY_BYTES:
            raise ValueError('workbook resource limit exceeded: inventory bytes')
        self.bytes_written += len(data)
        return data

    def write(self, text):
        data = self.account(text)
        if self.batch_budget is not None:
            self.batch_budget.consume(data)
        self.stream.write(data)

    def account_report(self, report):
        # Match the documented standalone, indented JSON representation without
        # allocating a second full report string just to measure its size.
        for chunk in json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(report):
            self.account(chunk)
        self.account('\n')


def bounded_text(parts):
    result, size = [], 0
    for part in parts:
        size += len(part)
        if size > MAX_XML_TEXT:
            raise ValueError('workbook resource limit exceeded: cell or shared string text')
        result.append(part)
    return ''.join(result)


@contextmanager
def inventory_output(destination, batch_budget=None):
    """Publish only a complete inventory; keep previous evidence on failure."""
    with tempfile.NamedTemporaryFile(mode='wb', dir=destination.parent,
                                     prefix='.xlsx-inventory-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            yield InventoryWriter(stream, batch_budget)
            stream.close()
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)


def read_snapshot(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('workbook symlinks are unsupported')
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('workbook requires a regular file')
        if info.st_size > MAX_ARCHIVE_BYTES:
            raise ValueError('workbook resource limit exceeded: archive bytes')
        data = stream.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError('workbook resource limit exceeded: archive bytes')
    return data


class BoundedWorkbook:
    def __init__(self, data):
        self.archive = zipfile.ZipFile(io.BytesIO(data))
        self.read_bytes = 0
        self.nodes = 0
        try:
            infos = self.archive.infolist()
            if len(infos) > MAX_ENTRIES:
                raise ValueError('workbook resource limit exceeded: archive entries')
            names, total = set(), 0
            for info in infos:
                name = info.filename
                if (name in names or name.startswith('/') or '\\' in name or
                        posixpath.normpath(name.rstrip('/')) != name.rstrip('/') or
                        name.startswith('../') or name.rstrip('/') in ('', '.', '..')):
                    raise ValueError('invalid or duplicate workbook member path')
                names.add(name)
                if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError('unsupported workbook compression or encryption')
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise ValueError('workbook member symlinks are unsupported')
                if info.file_size > MAX_MEMBER_BYTES:
                    raise ValueError('workbook resource limit exceeded: member bytes')
                total += info.file_size
                if total > MAX_EXPANDED_BYTES:
                    raise ValueError('workbook resource limit exceeded: expanded bytes')
            self.names = names
        except Exception:
            self.archive.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.archive.close()

    def xml(self, name):
        budget = min(MAX_MEMBER_BYTES, MAX_EXPANDED_BYTES - self.read_bytes)
        with self.archive.open(name) as stream:
            data = stream.read(budget + 1)
        self.read_bytes += len(data)
        if len(data) > budget:
            raise ValueError('workbook resource limit exceeded: decoded bytes')
        owner = self

        class Tree(ET.TreeBuilder):
            def __init__(self):
                super().__init__()
                self.depth = 0
                self.text_size = 0

            def start(self, tag, attributes):
                self.depth += 1
                owner.nodes += 1
                self.text_size = 0
                if self.depth > MAX_XML_DEPTH or owner.nodes > MAX_XML_NODES:
                    raise ValueError('workbook resource limit exceeded: XML structure')
                if len(tag) + sum(len(k) + len(v) for k, v in attributes.items()) > MAX_XML_TEXT:
                    raise ValueError('workbook resource limit exceeded: XML attributes')
                return super().start(tag, attributes)

            def end(self, tag):
                result = super().end(tag)
                self.depth -= 1
                self.text_size = 0
                return result

            def data(self, text):
                self.text_size += len(text)
                if self.text_size > MAX_XML_TEXT:
                    raise ValueError('workbook resource limit exceeded: XML text')
                return super().data(text)

            def doctype(self, name, pubid, system):
                raise ValueError('workbook XML DTDs are unsupported')

        return ET.fromstring(data, parser=ET.XMLParser(target=Tree()))
