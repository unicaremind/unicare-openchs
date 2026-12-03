"""Parse source syntax only. Never execute or assert clinical semantics."""
import re

FIELDS = {'ZYZD': 'principal_diagnosis', 'QTZD': 'secondary_diagnoses',
          'ZYSS': 'principal_procedure', 'QTSS': 'secondary_procedures',
          'NL': 'age', 'XSRTL': 'age_days', 'XSRTZ': 'birth_weight', 'XB': 'sex'}
TOKEN = re.compile(r'\s+|>=|<=|!=|==|[A-Za-z_][A-Za-z_0-9]*|\d+(?:\.\d+)?|[(){} ,∩=<>]')


class SyntaxFailure(ValueError):
    pass


class DRGParser:
    def __init__(self, source):
        self.source = source.replace('_x000D_', '\r')
        self.tokens = []
        cursor = 0
        while cursor < len(self.source):
            match = TOKEN.match(self.source, cursor)
            if not match:
                raise SyntaxFailure(f'unsupported token at offset {cursor}: {self.source[cursor:cursor+16]!r}')
            token = match.group()
            if not token.isspace():
                self.tokens.append(token.lower() if token.lower() in {'and', 'or', 'not', 'in', 'length'} else token)
            cursor = match.end()
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self, expected=None):
        token = self.peek()
        if token is None or (expected is not None and token != expected):
            raise SyntaxFailure(f'expected {expected!r}, got {token!r}, token {self.i}')
        self.i += 1
        return token

    def parse(self):
        if len(self.tokens) == 1 and self.tokens[0] in {'0', '1'}:
            return {'op': 'source_boolean_literal', 'value': int(self.tokens[0])}
        node = self.boolean('or')
        if self.peek() is not None:
            raise SyntaxFailure(f'trailing token {self.peek()!r}')
        return node

    def boolean(self, operator):
        child = (lambda: self.boolean('and')) if operator == 'or' else self.predicate
        nodes = [child()]
        while self.peek() == operator:
            self.take()
            nodes.append(child())
        return nodes[0] if len(nodes) == 1 else {'op': operator, 'args': nodes}

    def predicate(self):
        if self.peek() == 'not':
            self.take()
            return {'op': 'not', 'arg': self.predicate()}
        if self.peek() == '(':
            self.take()
            node = self.boolean('or')
            self.take(')')
            return node
        left = self.value()
        op = self.take()
        if op == 'not':
            self.take('in')
            op = 'not in'
        if op not in {'in', 'not in', '=', '==', '!=', '>=', '<=', '>', '<'}:
            raise SyntaxFailure(f'unsupported comparison {op!r}')
        return {'op': op, 'left': left, 'right': self.value()}

    def value(self):
        left = self.atom()
        while self.peek() == '∩':
            self.take()
            left = {'op': 'intersection', 'args': [left, self.atom()]}
        return left

    def atom(self):
        token = self.take()
        if token == '{':
            members = [self.value()]
            while self.peek() == ',':
                self.take()
                members.append(self.value())
            self.take('}')
            return {'op': 'collection', 'args': members}
        if token == 'length':
            self.take('(')
            value = self.value()
            self.take(')')
            return {'op': 'length', 'arg': value}
        if re.fullmatch(r'\d+(?:\.\d+)?', token):
            return {'op': 'number', 'value': float(token) if '.' in token else int(token)}
        if re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', token):
            return {'op': 'symbol', 'name': token}
        raise SyntaxFailure(f'expected value, got {token!r}')


def symbols(ast):
    found = set()
    def visit(node):
        if isinstance(node, dict):
            if node.get('op') == 'symbol':
                found.add(node['name'])
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
    visit(ast)
    return found


def typecheck(ast, set_types):
    """Check source operand categories, not list-membership business semantics."""
    scalar = {'ZYZD': 'DI', 'ZYSS': 'OP', 'NL': 'number', 'XSRTL': 'number', 'XSRTZ': 'number', 'XB': 'number'}
    collections = {'QTZD': 'DI[]', 'QTSS': 'OP[]', 'CC': 'DI[]', 'MCC': 'DI[]'}
    def infer(node):
        op = node['op']
        if op == 'source_boolean_literal':
            return 'boolean'
        if op == 'symbol':
            name = node['name']
            if name in scalar:
                return scalar[name]
            if name in collections:
                return collections[name]
            if name in set_types:
                if set_types[name] not in {'DI', 'OP'}:
                    raise SyntaxFailure(f'inconsistent set type: {name}')
                return set_types[name] + '[]'
            raise SyntaxFailure(f'unknown symbol: {name}')
        if op == 'number':
            return 'number'
        if op in {'collection', 'intersection'}:
            types = [infer(x) for x in node['args']]
            bases = {(x[:-2] if x.endswith('[]') else x) for x in types}
            if len(bases) != 1 or not bases <= {'DI', 'OP'}:
                raise SyntaxFailure(f'incompatible collection: {types}')
            if op == 'intersection' and any(not t.endswith('[]') for t in types):
                raise SyntaxFailure('intersection requires collections')
            return bases.pop() + '[]'
        if op == 'length':
            if not infer(node['arg']).endswith('[]'):
                raise SyntaxFailure('length requires a collection')
            return 'number'
        if op in {'and', 'or'}:
            if any(infer(x) != 'boolean' for x in node['args']):
                raise SyntaxFailure('boolean operands required')
            return 'boolean'
        if op == 'not':
            if infer(node['arg']) != 'boolean':
                raise SyntaxFailure('boolean operand required')
            return 'boolean'
        left, right = infer(node['left']), infer(node['right'])
        if op in {'in', 'not in'}:
            if not right.endswith('[]') or (left[:-2] if left.endswith('[]') else left) != right[:-2]:
                raise SyntaxFailure(f'incompatible membership: {left}, {right}')
        elif left != 'number' or right != 'number':
            raise SyntaxFailure(f'numeric comparison required: {left}, {right}')
        return 'boolean'
    return infer(ast)


DI_CODE = r'[A-Z][0-9]{2}(?:\.[0-9A-Za-z]+)?[+*]?'
OP_CODE = r'[0-9]{2}\.[0-9A-Za-z]+'


def dip_expression(value, kind):
    """Lexical structure with deliberate rejection of mixed + / | precedence."""
    text = re.sub(r'\s+', '', value or '')
    if not text:
        return {'op': 'blank'}
    if text == '所有诊断' and kind == 'DI':
        return {'op': 'any_diagnosis'}
    code = DI_CODE if kind == 'DI' else OP_CODE
    if kind == 'DI' and re.fullmatch(r'[A-Z][0-9]{2}(?:\.[0-9A-Za-z]+)?\+[A-Z][0-9]{2}(?:\.[0-9A-Za-z]+)?\*', text):
        return {'op': 'paired_diagnosis', 'value': text, 'kind': kind}
    if re.fullmatch(code, text):
        return {'op': 'code', 'value': text, 'kind': kind}
    if kind == 'DI' and re.fullmatch(f'{DI_CODE}-{DI_CODE}', text):
        return {'op': 'range', 'bounds': text.split('-'), 'kind': kind}
    if '|' in text and '+' in text and kind == 'OP':
        raise SyntaxFailure('mixed + and | precedence is not established')
    # Diagnosis +/* suffix belongs to the code; it is never a conjunction.
    separator = '|' if '|' in text else '+' if kind == 'OP' and '+' in text else None
    if separator:
        parts = text.split(separator)
        if any(not x for x in parts):
            raise SyntaxFailure('empty list operand')
        return {'op': 'alternatives' if separator == '|' else 'conjunction',
                'args': [dip_expression(x, kind) for x in parts]}
    raise SyntaxFailure(f'unsupported {kind} expression: {text!r}')
