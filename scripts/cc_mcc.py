"""Source-preserving CC tables and explicit-policy per-case facts."""
import copy
import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
FACT_FIELDS = {'drg.cc', 'drg.mcc'}


def referenced_facts(expression):
    fields = {expression['field']} & FACT_FIELDS if 'field' in expression else set()
    for arg in expression.get('args', []):
        fields |= referenced_facts(arg)
    if 'arg' in expression:
        fields |= referenced_facts(expression['arg'])
    return fields


def compile_cc_data(rows):
    entries, exclusions, hashes = {}, {}, set()
    for row in rows:
        source, raw = row['source'], row['raw']
        if row['system'] != 'DRG':
            continue
        if source['sheet'] == 'CC' and row['kind'] == 'cc_entry':
            if raw['A'] in entries:
                raise ValueError('duplicate CC code: ' + raw['A'])
            entries[raw['A']] = {'category': raw['D'], 'exclusion': None if raw['C'] == '无' else raw['C'],
                                 'source': source}
            hashes.add(source['sha256'])
        elif source['sheet'] == '排除表' and row['kind'] == 'set_member':
            exclusions.setdefault(raw['A'], []).append({'code': raw['B'], 'source': source})
            hashes.add(source['sha256'])
    if not entries:
        return None
    if len(hashes) != 1:
        raise ValueError('CC and exclusion tables must share one source snapshot')
    return {'source_sha256': next(iter(hashes)), 'entries': entries, 'exclusions': exclusions}


class CCMCCProvider:
    def __init__(self, data, policy):
        validator = Draft202012Validator(json.loads((ROOT/'schemas/cc-mcc-policy.schema.json').read_text()))
        validator.validate(policy)
        if not isinstance(data, dict) or set(data) != {'source_sha256', 'entries', 'exclusions'}:
            raise ValueError('invalid CC data envelope')
        if not isinstance(data['source_sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', data['source_sha256']):
            raise ValueError('invalid CC source hash')
        if policy['source_sha256'] != data['source_sha256']:
            raise ValueError('CC/MCC policy source differs from data')
        self.data = copy.deepcopy(data)
        self.policy = copy.deepcopy(policy)
        self.exclusions = {}
        if not isinstance(data['entries'], dict) or not isinstance(data['exclusions'], dict):
            raise ValueError('CC entries and exclusions must be objects')
        def check_source(source):
            if not isinstance(source, dict) or source.get('sha256') != data['source_sha256'] or not source.get('cells'):
                raise ValueError('CC source provenance mismatch')
        for name, members in data['exclusions'].items():
            if not isinstance(members, list):
                raise ValueError('exclusion members must be a list')
            index = {}
            for member in members:
                if not isinstance(member, dict) or not isinstance(member.get('code'), str) or not member['code']:
                    raise ValueError('invalid exclusion member')
                check_source(member.get('source'))
                index.setdefault(member['code'], []).append(copy.deepcopy(member['source']))
            self.exclusions[name] = index
        for code, entry in data['entries'].items():
            if not isinstance(code, str) or not code or not isinstance(entry, dict) or set(entry) != {'category', 'exclusion', 'source'}:
                raise ValueError('invalid CC entry')
            if entry['category'] not in ('CC', 'MCC'):
                raise ValueError('invalid CC category')
            check_source(entry['source'])
            exclusion = entry['exclusion']
            if exclusion is not None and (not isinstance(exclusion, str) or exclusion not in self.exclusions):
                raise ValueError('missing CC exclusion set')

    def compute(self, facts):
        if not isinstance(facts.get('principal_diagnosis'), str):
            raise ValueError('CC provider requires validated principal diagnosis')
        principal = facts['principal_diagnosis']
        diagnoses = facts.get('secondary_diagnoses')
        complete = isinstance(diagnoses, list) and facts.get('secondary_diagnoses_complete', True)
        retained = {'CC': False, 'MCC': False}
        evidence = []
        for index, code in enumerate(diagnoses or []):
            entry = self.data['entries'].get(code)
            if entry is None:
                continue
            exclusion = entry['exclusion']
            excluded_by = self.exclusions.get(exclusion, {}).get(principal, [])
            duplicate = code == principal and self.policy['principal_duplicate'] == 'exclude'
            reason = 'principal_duplicate' if duplicate else 'exclusion_match' if excluded_by else 'no_exclusion' if exclusion is None else 'exclusion_not_matched'
            excluded = duplicate or bool(excluded_by)
            retained[entry['category']] |= not excluded
            evidence.append({'case_path': f'/case/secondary_diagnoses/{index}',
                             'principal_case_path': '/case/principal_diagnosis',
                             'category': entry['category'], 'outcome': 'excluded' if excluded else 'retained',
                             'reason': reason, 'source': copy.deepcopy(entry['source']), 'exclusion': exclusion,
                             'exclusion_sources': copy.deepcopy(excluded_by)})
        values = {'drg.' + category.lower(): True if value else False if complete else None
                  for category, value in retained.items()}
        return {'values': values, 'policy': copy.deepcopy(self.policy), 'evidence': evidence,
                'missing_paths': {field: list(facts.get('_missing_paths', {}).get(
                    'secondary_diagnoses', ['/case/secondary_diagnoses'])) if value is None else []
                                  for field, value in values.items()}}
