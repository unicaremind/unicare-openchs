"""Bound external case/context files and JSON-compatible Python objects."""
import math
import os
from pathlib import Path
import stat

from bounded_json import JSONBudget, bounded_json_loads

MAX_CASE_FILE_BYTES = 1024 * 1024
MAX_CONTEXT_FILE_BYTES = 16 * 1024
MAX_REQUEST_DEPTH = 32
MAX_REQUEST_TOKENS = 100_000
MAX_REQUEST_STRING_BYTES = 1024 * 1024
MAX_SECONDARY_CODES = 10_000


def read_request_json(path, *, source):
    limit = {'case': MAX_CASE_FILE_BYTES, 'context': MAX_CONTEXT_FILE_BYTES}[source]
    path = Path(path)
    if path.is_symlink():
        raise ValueError('request symlinks are unsupported: ' + source)
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('request requires a regular file: ' + source)
        if info.st_size > limit:
            raise ValueError('request resource limit exceeded: file bytes: ' + source)
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('request resource limit exceeded: file bytes: ' + source)
    return bounded_json_loads(data, source=source, budget=JSONBudget(max_tokens=MAX_REQUEST_TOKENS))


def check_request_object(value, *, source):
    """Iterate lazily so a wide list never becomes an unbounded work stack."""
    def children(container):
        if type(container) is dict:
            for key, item in container.items():
                if type(key) is not str:
                    raise ValueError('invalid request JSON key: ' + source)
                yield key
                yield item
        else:
            yield from container

    tokens = string_bytes = 0
    active = set()
    stack = [(iter((value,)), 0, None)]
    while stack:
        iterator, depth, identity = stack[-1]
        try:
            item = next(iterator)
        except StopIteration:
            stack.pop()
            if identity is not None:
                active.remove(identity)
            continue
        tokens += 1
        if tokens > MAX_REQUEST_TOKENS:
            raise ValueError('request resource limit exceeded: tokens: ' + source)
        if type(item) in (dict, list):
            if id(item) in active:
                raise ValueError('request JSON contains a cycle: ' + source)
            if depth + 1 > MAX_REQUEST_DEPTH:
                raise ValueError('request resource limit exceeded: depth: ' + source)
            active.add(id(item))
            stack.append((iter(children(item)), depth + 1, id(item)))
        elif type(item) is str:
            remaining = MAX_REQUEST_STRING_BYTES - string_bytes
            if len(item) > remaining:
                raise ValueError('request resource limit exceeded: string bytes: ' + source)
            try:
                string_bytes += len(item.encode('utf-8'))
            except UnicodeEncodeError:
                raise ValueError('invalid request JSON string: ' + source) from None
            if string_bytes > MAX_REQUEST_STRING_BYTES:
                raise ValueError('request resource limit exceeded: string bytes: ' + source)
        elif type(item) is float:
            if not math.isfinite(item):
                raise ValueError('invalid request JSON number: ' + source)
        elif item is not None and type(item) not in (bool, int):
            raise ValueError('invalid request JSON value: ' + source)


def check_case_limits(case):
    if type(case) is dict:
        for field in ('secondary_diagnoses', 'secondary_procedures'):
            codes = case.get(field)
            if type(codes) is list and len(codes) > MAX_SECONDARY_CODES:
                raise ValueError('request resource limit exceeded: ' + field)
    check_request_object(case, source='case')
