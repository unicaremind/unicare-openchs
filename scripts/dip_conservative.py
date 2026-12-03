"""Source-bound, research-only conservative-candidate facts; no input rewriting."""
import copy
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from jsonschema import Draft202012Validator
from dip_mixed_expression import row_hash
from rule_syntax import OP_CODE
from code_dictionary import validate_dictionaries, closure

PROVIDER = 'dip.conservative'
FIELD = 'dip.conservative_eligible'
SHEET = '五、不纳入分组的主要手术操作'
MAX_ROWS = 10_000
MAX_PROCEDURES = 10_001
MAX_EVIDENCE = 128
CONDITIONAL = 'A00-A09|C15-C26|D01|D12|D13|D37|I85|K20-K93作为主要诊断，可作为主要手术操作'
# Expand only the category intervals literally present in the supported source
# note. Descendants must still come from explicit dictionary closures.
CONDITIONAL_ROOTS = tuple(
    [f'A{i:02d}' for i in range(10)] + [f'C{i:02d}' for i in range(15, 27)]
    + ['D01', 'D12', 'D13', 'D37', 'I85'] + [f'K{i:02d}' for i in range(20, 94)])


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def valid_operation_code(value):
    # Match the MedicalCase structural boundary; dictionary membership remains
    # a separate concern. Never trim a code before source-list lookup.
    return isinstance(value, str) and 1 <= len(value) <= 128 and re.search(r'\s', value) is None


def referenced(expression):
    return expression.get('field') == FIELD or any(referenced(c) for c in expression.get('args', [])) or (
        'arg' in expression and referenced(expression['arg']))


def classify(note):
    normalized = re.sub(r'\s+', '', note)
    actions = {'按保守治疗入组': 'conservative', '不可作为主要手术操作': 'restricted_principal',
               CONDITIONAL: 'conditional_principal'}
    if normalized not in actions:
        raise ValueError('unsupported conservative source action')
    return actions[normalized]


def compile_data(verified_rows, source_hash):
    rows = [{'id': r['id'], 'source': copy.deepcopy(r['source']), 'raw': copy.deepcopy(r['raw']),
             'source_row_sha256': row_hash(r['raw'])} for r in verified_rows
            if r['source']['sheet'] == SHEET and r['kind'] == 'eligibility_rule']
    return {'status': 'draft', 'source_sha256': source_hash, 'rows': sorted(rows, key=lambda r:r['source']['row'])}


class ConservativeProvider:
    def __init__(self, data, policy, dictionaries=None):
        schema = json.loads((Path(__file__).resolve().parents[1]/'schemas/dip-conservative-policy.schema.json').read_text())
        error = next(Draft202012Validator(schema).iter_errors(policy), None)
        if error is not None:
            raise ValueError('invalid conservative policy: ' + error.message)
        if (not isinstance(data, dict) or set(data) != {'status', 'source_sha256', 'rows'}
                or data['status'] != 'draft' or data['source_sha256'] != policy['source_sha256']
                or not isinstance(data['rows'], list) or not 1 <= len(data['rows']) <= MAX_ROWS):
            raise ValueError('invalid conservative data envelope or source')
        if canonical_hash(data) != policy['data_sha256']:
            raise ValueError('conservative data hash mismatch')
        self.policy = copy.deepcopy(policy)
        self.entries = {}
        self.counts = Counter()
        seen_rows = set()
        workbooks = set()
        for row in data['rows']:
            if not isinstance(row, dict) or set(row) != {'id', 'source', 'raw', 'source_row_sha256'}:
                raise ValueError('invalid conservative source row')
            raw, source = row['raw'], row['source']
            if (not isinstance(raw, dict) or set(raw) != {'A', 'B', 'C'}
                    or not all(isinstance(v, str) and v.strip() for v in raw.values())
                    or not re.fullmatch(OP_CODE, raw['A']) or row_hash(raw) != row['source_row_sha256']):
                raise ValueError('invalid conservative raw row or row hash')
            if (not isinstance(source, dict) or set(source) != {'workbook', 'sha256', 'sheet', 'row', 'cells'}
                    or source['sha256'] != policy['source_sha256'] or source['sheet'] != SHEET
                    or type(source['row']) is not int or source['row'] < 3
                    or not isinstance(source['workbook'], str) or not source['workbook']
                    or not isinstance(source['cells'], list) or len(source['cells']) != 3
                    or not all(isinstance(c, str) for c in source['cells'])
                    or set(source['cells']) != {f'{c}{source["row"]}' for c in 'ABC'}
                    or row['id'] != f'DIP:{SHEET}:{source["row"]}'):
                raise ValueError('conservative source provenance mismatch')
            if raw['A'] in self.entries or row['id'] in seen_rows:
                raise ValueError('duplicate conservative source code or row')
            action = classify(raw['C'])
            self.entries[raw['A']] = {'action': action, 'source': copy.deepcopy(source),
                                      'source_row_sha256': row['source_row_sha256']}
            self.counts[action] += 1
            seen_rows.add(row['id'])
            workbooks.add(source['workbook'])
        if len(workbooks) != 1:
            raise ValueError('conservative data requires one source workbook')
        self.condition_codes = None
        self.condition_dictionary_hash = None
        condition = policy.get('principal_condition')
        if condition is not None:
            validate_dictionaries(dictionaries)
            dictionary = dictionaries.get('diagnosis')
            if (dictionary is None or dictionary['code_system'] != condition['code_system']
                    or dictionary['version'] != condition['version']):
                raise ValueError('conservative condition diagnosis dictionary mismatch')
            # Require every source category: a missing closure is configuration
            # failure, never negative evidence about a patient's diagnosis.
            self.condition_codes = frozenset(code for root in CONDITIONAL_ROOTS
                                            for code in closure(dictionaries, 'diagnosis', root))
            self.condition_dictionary_hash = canonical_hash(dictionary)

    def validate_rule_sources(self, rules):
        # The principal review gate applies even without a conservative fact
        # predicate. Cross-workbook policy applicability is not implemented.
        if any(rule['source']['sha256'] != self.policy['source_sha256'] for rule in rules):
            raise ValueError('conservative policy source differs from candidate rule source')

    def principal_assessment(self, principal, facts):
        entry = self.entries.get(principal)
        result = {'value': None, 'case_path': '/case/principal_procedure',
                  'scope': 'principal_only', 'action_applied': False}
        if principal is None:
            result['reason'] = ('NO_KNOWN_PRINCIPAL_OPERATION' if facts.get('procedures_complete') is True
                                else 'PRINCIPAL_OPERATION_MISSING')
        elif entry is None or entry['action'] == 'conservative':
            result['reason'] = 'SOURCE_HAS_NO_PRINCIPAL_ADMISSIBILITY_DECISION'
        elif entry['action'] == 'restricted_principal':
            result.update(value=False, reason='SOURCE_DISALLOWS_PRINCIPAL_OPERATION')
        elif self.condition_codes is None:
            result['reason'] = 'CONDITIONAL_DIAGNOSIS_DICTIONARY_NOT_CONFIGURED'
        else:
            diagnosis = facts.get('principal_diagnosis')
            if diagnosis is not None and (not isinstance(diagnosis, str) or not diagnosis):
                raise ValueError('conservative condition requires validated principal diagnosis')
            result.update(value=None if diagnosis is None else diagnosis in self.condition_codes,
                          reason='PRINCIPAL_DIAGNOSIS_MISSING' if diagnosis is None else
                          'SOURCE_DIAGNOSIS_CONDITION_MATCHED' if diagnosis in self.condition_codes else
                          'SOURCE_DIAGNOSIS_CONDITION_NOT_MATCHED',
                          diagnosis_case_path='/case/principal_diagnosis',
                          dictionary_sha256=self.condition_dictionary_hash,
                          dictionary=copy.deepcopy(self.policy['principal_condition']))
        if entry is not None:
            result.update(copy.deepcopy(entry))
        return result

    def compute(self, facts):
        # Derive from original fields, not caller-supplied private/effective views.
        principal = facts.get('principal_procedure')
        secondary = facts.get('secondary_procedures')
        complete = facts.get('procedures_complete', False)
        if (type(complete) is not bool or (principal is not None and not valid_operation_code(principal))
                or (secondary is not None and not isinstance(secondary, list))
                or any(not valid_operation_code(c) for c in secondary or [])
                or (complete and ('principal_procedure' not in facts or secondary is None))):
            raise ValueError('conservative provider requires validated original procedures')
        if len(secondary or []) + int(principal is not None) > MAX_PROCEDURES:
            raise ValueError('conservative procedure limit exceeded')
        for name in ('procedure_code_system', 'procedure_code_system_version'):
            if facts.get(name) != self.policy[name]:
                raise ValueError('conservative policy case dictionary mismatch')
        condition = self.policy.get('principal_condition')
        if condition is not None and (
                facts.get('diagnosis_code_system') != condition['code_system']
                or facts.get('diagnosis_code_system_version') != condition['version']):
            raise ValueError('conservative condition case diagnosis dictionary mismatch')
        items = [(principal, '/case/principal_procedure')] if principal is not None else []
        items.extend((c, f'/case/secondary_procedures/{i}') for i,c in enumerate(secondary or []))
        counts, evidence = Counter(), []
        for code, path in items:
            entry = self.entries.get(code)
            action = entry['action'] if entry else 'nonconservative'
            counts[action] += 1
            if len(evidence) < MAX_EVIDENCE:
                evidence.append({'case_path': path, 'classification': action,
                                 'principal_restriction_applies': path == '/case/principal_procedure'
                                     if action in ('restricted_principal', 'conditional_principal') else None,
                                 **copy.deepcopy(entry or {})})
        unresolved = counts['restricted_principal'] + counts['conditional_principal']
        value = False if counts['nonconservative'] else None if unresolved or not complete else True
        reasons = []
        if counts['nonconservative']:
            reasons.append('DIP_NONCONSERVATIVE_OPERATION_PRESENT')
        if unresolved:
            reasons.append('DIP_OPERATION_ACTION_UNRESOLVED')
        if not complete:
            reasons.append('DIP_PROCEDURES_INCOMPLETE')
        missing = []
        if value is None:
            if not complete:
                missing.append('/case/procedures_complete')
            if unresolved:
                missing.append('/policy/dip-conservative/restricted_or_conditional')
        return {'value': value, 'reason_codes': reasons, 'missing_paths': missing,
                'principal_admissibility': self.principal_assessment(principal, facts),
                'scope': self.policy['scope'], 'matching': self.policy['matching'],
                'source_sha256': self.policy['source_sha256'], 'data_sha256': self.policy['data_sha256'],
                'classification_counts': dict(sorted(counts.items())), 'evidence': evidence,
                'evidence_total': len(items), 'evidence_truncated': len(items) > len(evidence),
                'production_ready': False}
