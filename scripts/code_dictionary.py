"""Finite, explicit dictionary closures. No prefix or inferred ICD hierarchy."""

FIELD_DICTIONARIES = {
    'principal_diagnosis': 'diagnosis', 'secondary_diagnoses': 'diagnosis', 'all_diagnoses': 'diagnosis',
    'principal_procedure': 'procedure', 'secondary_procedures': 'procedure', 'all_procedures': 'procedure',
}


def check_dictionary_field(expression):
    expected = FIELD_DICTIONARIES.get(expression.get('field'))
    if expected is None or expression.get('dictionary') != expected:
        raise ValueError('dictionary namespace does not match code field')


def validate_dictionaries(dictionaries):
    if not isinstance(dictionaries, dict):
        raise ValueError('dictionaries must be an object')
    for name, dictionary in dictionaries.items():
        if not isinstance(dictionary, dict) or not set(dictionary) <= {'code_system', 'version', 'closures', 'lifecycle'} or \
                not {'code_system', 'version', 'closures'} <= set(dictionary):
            raise ValueError(f'invalid dictionary: {name}')
        for field in ('code_system', 'version'):
            if not isinstance(dictionary[field], str) or not dictionary[field].strip():
                raise ValueError(f'invalid dictionary {field}: {name}')
        closures = dictionary['closures']
        if not isinstance(closures, dict):
            raise ValueError(f'invalid dictionary closures: {name}')
        for node, members in closures.items():
            if (not isinstance(node, str) or not node or not isinstance(members, list) or
                    any(not isinstance(c, str) or not c or c.strip() != c for c in members) or
                    len(set(members)) != len(members) or node not in members):
                raise ValueError(f'invalid dictionary closure: {name}/{node}')
        lifecycle = dictionary.get('lifecycle', {})
        if not isinstance(lifecycle, dict) or set(lifecycle) != set(closures):
            if lifecycle:
                raise ValueError(f'invalid dictionary lifecycle: {name}')
        for code, item in lifecycle.items():
            if (not isinstance(item, dict) or
                    set(item) != {'status', 'replaced_by', 'effective_from', 'effective_until'} or
                    item['status'] not in ('active', 'retired') or
                    not isinstance(item['replaced_by'], list) or
                    len(set(item['replaced_by'])) != len(item['replaced_by']) or
                    any(not isinstance(replacement, str) or not replacement.strip()
                        for replacement in item['replaced_by'])):
                raise ValueError(f'invalid dictionary lifecycle: {name}/{code}')
            if item['status'] == 'active' and item['replaced_by']:
                raise ValueError(f'active dictionary node has replacements: {name}/{code}')
            for field in ('effective_from', 'effective_until'):
                value = item[field]
                if value is not None:
                    try:
                        from datetime import date
                        date.fromisoformat(value)
                    except (TypeError, ValueError):
                        raise ValueError(f'invalid dictionary lifecycle date: {name}/{code}') from None
            start, end = item['effective_from'], item['effective_until']
            if start and end and end < start:
                raise ValueError(f'invalid dictionary lifecycle interval: {name}/{code}')
            if any(replacement not in closures for replacement in item['replaced_by']):
                raise ValueError(f'missing dictionary replacement: {name}/{code}')
            if code in item['replaced_by']:
                raise ValueError(f'dictionary node cannot replace itself: {name}/{code}')
        replacement_edges = {code: tuple(item['replaced_by']) for code, item in lifecycle.items()}
        visiting, visited = set(), set()

        def visit_replacements(code):
            if code in visiting:
                raise ValueError(f'dictionary replacement contains a cycle: {name}')
            if code in visited:
                return
            visiting.add(code)
            for replacement in replacement_edges[code]:
                visit_replacements(replacement)
            visiting.remove(code)
            visited.add(code)

        for code in replacement_edges:
            visit_replacements(code)


def closure(dictionaries, name, node):
    if dictionaries is None or name not in dictionaries or node not in dictionaries[name]['closures']:
        raise ValueError(f'missing dictionary closure: {name}/{node}')
    return dictionaries[name]['closures'][node]


def check_dictionary_refs(expression, dictionaries):
    if expression.get('op') == 'code_descendant_of':
        check_dictionary_field(expression)
        closure(dictionaries, expression['dictionary'], expression['code'])
    for arg in expression.get('args', []):
        check_dictionary_refs(arg, dictionaries)
    if 'arg' in expression:
        check_dictionary_refs(expression['arg'], dictionaries)
