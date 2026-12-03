"""Check structural budgets before allocating decoded JSON objects."""
import io
import json
import math

MAX_JSON_DEPTH = 32
MAX_JSON_TOKENS = 1_000_000


class JSONBudget:
    def __init__(self, max_tokens=None):
        self.tokens = 0
        self.max_tokens = max_tokens


def _check_structure(text, source, budget):
    # This is a resource scan, not a replacement JSON grammar. The standard
    # decoder still rejects malformed input. Count keys as well as values.
    depth, tokens = 0, budget.tokens
    limit = MAX_JSON_TOKENS if budget.max_tokens is None else min(MAX_JSON_TOKENS, budget.max_tokens)
    in_string = escaped = in_atom = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char in ' \t\r\n,:':
            in_atom = False
            continue
        if char == '"':
            tokens += 1
            in_string, in_atom = True, False
        elif char in '[{':
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError('JSON resource limit exceeded: depth: ' + source)
            tokens += 1
            in_atom = False
        elif char in ']}':
            depth -= 1
            in_atom = False
        elif not in_atom:
            tokens += 1
            in_atom = True
        if tokens > limit:
            raise ValueError('JSON resource limit exceeded: tokens: ' + source)
    budget.tokens = tokens


def bounded_json_loads(data, *, source='JSON', budget=None):
    text = data.decode('utf-8') if isinstance(data, bytes) else data
    if budget is None:
        budget = JSONBudget()
    _check_structure(text, source, budget)

    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                # Do not include keys or values: request fields may be sensitive.
                raise ValueError('invalid JSON: duplicate object key: ' + source)
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError('invalid JSON: non-finite number: ' + source)

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            return reject_constant(value)
        return number

    return json.loads(text, object_pairs_hook=object_pairs,
                      parse_constant=reject_constant, parse_float=finite_float)


def bounded_json_lines(data, *, source='JSONL', budget=None):
    if budget is None:
        budget = JSONBudget()
    records = []
    # Iteration avoids allocating a list for arbitrarily many blank lines.
    for number, line in enumerate(io.BytesIO(data), 1):
        if line.strip():
            records.append(bounded_json_loads(line, source=f'{source}:{number}', budget=budget))
    return records
