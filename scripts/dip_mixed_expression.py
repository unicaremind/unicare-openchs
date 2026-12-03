"""Explicit research interpretations; never the default DIP parser precedence."""
import hashlib
import json
import re
from rule_syntax import OP_CODE, SyntaxFailure

MAX_EXPRESSION_BYTES = 8192
MAX_OPERANDS = 64


def row_hash(raw):
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def parse_mixed_operation(value, precedence):
    if precedence not in ('and_first', 'or_first'):
        raise SyntaxFailure('explicit mixed operation precedence required')
    if not isinstance(value, str) or len(value.encode()) > MAX_EXPRESSION_BYTES:
        raise SyntaxFailure('mixed operation expression byte limit exceeded')
    text = re.sub(r'\s+', '', value)
    if '+' not in text or '|' not in text:
        raise SyntaxFailure('row policy requires a mixed operation expression')
    operands = re.split(r'[+|]', text)
    if len(operands) > MAX_OPERANDS:
        raise SyntaxFailure('mixed operation operand limit exceeded')
    if any(not re.fullmatch(OP_CODE, code) for code in operands):
        raise SyntaxFailure('unsupported mixed operation operand')
    outer, inner = ('|', '+') if precedence == 'and_first' else ('+', '|')
    def combine(separator, children):
        return children[0] if len(children) == 1 else {
            'op': 'alternatives' if separator == '|' else 'conjunction', 'args': children}
    return combine(outer, [combine(inner, [{'op': 'code', 'kind': 'OP', 'value': code}
                                           for code in part.split(inner)])
                           for part in text.split(outer)])
