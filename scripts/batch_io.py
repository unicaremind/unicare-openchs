"""Streaming, bounded JSONL input for offline execution and evidence review."""
import os
from pathlib import Path
import stat

from bounded_json import JSONBudget, bounded_json_loads

MAX_BATCH_BYTES = 32 * 1024 * 1024
MAX_BATCH_ROWS = 1000
MAX_LINE_BYTES = 1024 * 1024
MAX_ROW_TOKENS = 100_000


def read_records(path, *, digest=None):
    """Yield (physical line, value, error code); resource failures abort the run."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError('batch symlinks are unsupported')
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('batch requires a regular file')
        if info.st_size > MAX_BATCH_BYTES:
            raise ValueError('batch resource limit exceeded: total bytes')
        total = rows = line_number = 0
        while True:
            line = stream.readline(min(MAX_LINE_BYTES, MAX_BATCH_BYTES - total) + 1)
            if not line:
                break
            line_number += 1
            total += len(line)
            if total > MAX_BATCH_BYTES:
                raise ValueError('batch resource limit exceeded: total bytes')
            if len(line) > MAX_LINE_BYTES:
                raise ValueError('batch resource limit exceeded: line bytes')
            if digest is not None:
                digest.update(line)
            if not line.strip():
                continue
            rows += 1
            if rows > MAX_BATCH_ROWS:
                raise ValueError('batch resource limit exceeded: rows')
            try:
                value = bounded_json_loads(line, source=f'row:{line_number}',
                                           budget=JSONBudget(max_tokens=MAX_ROW_TOKENS))
            except ValueError:
                yield line_number, None, 'INPUT_JSON_INVALID'
            else:
                yield line_number, value, None
