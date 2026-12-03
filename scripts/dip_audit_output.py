"""Bounded, atomic output helpers for DIP audit profilers."""
import hashlib
import os
from pathlib import Path
import stat
import tempfile

MAX_LEDGER_BYTES = 128 * 1024 * 1024
MAX_SUMMARY_BYTES = 4 * 1024 * 1024


def _write(path, chunks, limit, label):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(dir=path.parent, prefix='.dip-output-')
    temporary = Path(temporary_name)
    digest = hashlib.sha256()
    total = 0
    try:
        # Retain raw-descriptor ownership even if wrapping it in a stream
        # fails. closefd=False avoids double-close after a normal stream exit.
        try:
            with os.fdopen(descriptor, 'wb', closefd=False) as stream:
                for chunk in chunks:
                    data = chunk if isinstance(chunk, bytes) else chunk.encode('utf-8')
                    if total + len(data) > limit:
                        raise ValueError(f'DIP audit resource limit exceeded: {label} bytes')
                    stream.write(data)
                    digest.update(data)
                    total += len(data)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(descriptor)
        temporary.replace(path)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)
    return digest.hexdigest(), total


def write_jsonl(path, records, *, limit=None):
    if limit is None:
        limit = MAX_LEDGER_BYTES
    return _write(path,
                  (record if isinstance(record, bytes) else record + '\n' for record in records),
                  limit, 'ledger')


def write_text(path, text, *, limit=None):
    if limit is None:
        limit = MAX_SUMMARY_BYTES
    return _write(path, [text], limit, 'summary')
