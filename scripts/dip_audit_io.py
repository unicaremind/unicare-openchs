"""Bound DIP audit inputs and hash exactly the bytes supplied to the decoder."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat

from bounded_json import JSONBudget, bounded_json_loads

MAX_AUDIT_BYTES = 128 * 1024 * 1024
MAX_AUDIT_LINE_BYTES = 1024 * 1024
MAX_AUDIT_ROWS = 250_000
MAX_AUDIT_TOKENS = 32_000_000
MAX_ROW_TOKENS = 100_000
MAX_POLICY_BYTES = 64 * 1024
MAX_SELECTED_ROWS = 25_000


@contextmanager
def regular_input(path, limit):
    path = Path(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if path.is_symlink():
        raise ValueError('DIP audit input symlinks are unsupported')
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('DIP audit input requires a regular file')
        if info.st_size > limit:
            raise ValueError('DIP audit resource limit exceeded: input bytes')
        yield stream


def read_policy(path):
    with regular_input(path, MAX_POLICY_BYTES) as stream:
        data = stream.read(MAX_POLICY_BYTES + 1)
    if len(data) > MAX_POLICY_BYTES:
        raise ValueError('DIP audit resource limit exceeded: policy bytes')
    policy = bounded_json_loads(data, source='DIP table policy', budget=JSONBudget(max_tokens=10_000))
    if not isinstance(policy, dict):
        raise ValueError('DIP table policy requires an object')
    return policy, hashlib.sha256(data).hexdigest()


def _check_row(row):
    if not isinstance(row, dict):
        raise ValueError('DIP audit row requires an object')
    source = row.get('source')
    if (not all(isinstance(row.get(key), str) for key in ('id', 'system', 'kind')) or
            not isinstance(row.get('raw'), dict) or not isinstance(source, dict) or
            not all(isinstance(source.get(key), str) for key in ('sheet', 'workbook', 'sha256')) or
            type(source.get('row')) is not int or source['row'] < 1 or
            not isinstance(source.get('cells'), list) or
            not all(isinstance(cell, str) for cell in source['cells'])):
        raise ValueError('invalid DIP audit row envelope')


def read_audit_rows(path, select):
    """Decode every record strictly, retain selected rows, and hash raw JSONL.

    The digest identifies bytes consumed from one file descriptor. This does not
    provide an atomic point-in-time snapshot against uncoordinated in-place edits.
    """
    digest = hashlib.sha256()
    rows = []
    total_bytes = total_tokens = count = 0
    with regular_input(path, MAX_AUDIT_BYTES) as stream:
        while True:
            remaining = MAX_AUDIT_BYTES - total_bytes
            line = stream.readline(min(MAX_AUDIT_LINE_BYTES, remaining) + 1)
            if not line:
                break
            if len(line) > remaining:
                raise ValueError('DIP audit resource limit exceeded: total bytes')
            if len(line) > MAX_AUDIT_LINE_BYTES:
                raise ValueError('DIP audit resource limit exceeded: line bytes')
            count += 1
            if count > MAX_AUDIT_ROWS:
                raise ValueError('DIP audit resource limit exceeded: rows')
            budget = JSONBudget(max_tokens=min(MAX_ROW_TOKENS, MAX_AUDIT_TOKENS - total_tokens))
            row = bounded_json_loads(line, source='DIP audit row', budget=budget)
            total_tokens += budget.tokens
            total_bytes += len(line)
            digest.update(line)
            _check_row(row)
            if select(row):
                if len(rows) >= MAX_SELECTED_ROWS:
                    raise ValueError('DIP audit resource limit exceeded: selected rows')
                rows.append(row)
    return rows, digest.hexdigest()
