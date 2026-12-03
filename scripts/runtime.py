"""Small deterministic three-valued predicate runtime."""
import math
from code_dictionary import closure, check_dictionary_field
from count_intersection import evaluate_count

UNKNOWN='unknown'
MAX_TRACE_EVENTS = 1000
SCALAR_CODE_FIELDS = {'principal_diagnosis', 'principal_procedure'}
LIST_CODE_FIELDS = {'secondary_diagnoses', 'all_diagnoses', 'secondary_procedures', 'all_procedures'}
NUMERIC_FIELDS = {'age', 'age_days', 'birth_weight'}
BOOLEAN_FIELDS = {'drg.cc', 'drg.mcc', 'dip.conservative_eligible'}


def check_comparison_value(field, value):
    if field in NUMERIC_FIELDS:
        valid = type(value) is int or (type(value) is float and math.isfinite(value))
    elif field in BOOLEAN_FIELDS:
        valid = type(value) is bool
    elif field == 'sex':
        valid = type(value) is str and value in ('male', 'female', 'other')
    elif field in SCALAR_CODE_FIELDS:
        valid = type(value) is str and 0 < len(value) <= 128 and not any(c.isspace() for c in value)
    else:
        valid = False
    if not valid:
        raise ValueError('comparison value does not match field type')


def check_trace_limit(limit):
    if type(limit) is not int or not 0 <= limit <= MAX_TRACE_EVENTS:
        raise ValueError(f'trace_limit must be an integer between 0 and {MAX_TRACE_EVENTS}')

def evaluate(expr, case, sets, dictionaries=None):
    op=expr['op']
    if op in ('eq', 'lt', 'lte', 'gt', 'gte'):
        field = expr.get('field')
        if op != 'eq' and field not in NUMERIC_FIELDS:
            raise ValueError('ordered comparison requires a numeric field')
        check_comparison_value(field, expr.get('value'))
    if op in ('in_set', 'any_in_set', 'all_codes_present'):
        allowed = SCALAR_CODE_FIELDS if op == 'in_set' else LIST_CODE_FIELDS
        if expr.get('field') not in allowed:
            raise ValueError('membership predicate does not match code field type')
    if op == 'is_empty':
        field = expr['field']
        if field not in ('principal_procedure', 'secondary_procedures', 'all_procedures'):
            raise ValueError('unsupported emptiness field: ' + field)
        value = case.get(field)
        if field == 'principal_procedure':
            if value is not None:
                return False
            return True if case.get('procedures_complete') is True else UNKNOWN
        if value is None:
            return UNKNOWN
        if not isinstance(value, list):
            raise ValueError('emptiness requires a procedure list')
        if value:
            return False
        return True if case.get(field + '_complete') is True else UNKNOWN
    if op == 'count_intersection':
        return evaluate_count(expr, case, sets)
    if op=='literal': return expr['value']
    if op in ('all','any'):
        vals=[evaluate(x,case,sets,dictionaries) for x in expr['args']]
        if op=='all':
            if False in vals:return False
            return UNKNOWN if UNKNOWN in vals else True
        if True in vals:return True
        return UNKNOWN if UNKNOWN in vals else False
    if op=='not':
        v=evaluate(expr['arg'],case,sets,dictionaries); return UNKNOWN if v==UNKNOWN else not v
    if op in ('in_set', 'any_in_set') and expr['set'] not in sets:
        # Missing rule data is a configuration failure, never a negative match.
        # In particular, NOT(missing-set membership) must not select a default.
        raise ValueError('missing membership set: ' + expr['set'])
    if op == 'code_descendant_of':
        check_dictionary_field(expr)
    members = closure(dictionaries, expr['dictionary'], expr['code']) if op == 'code_descendant_of' else None
    field=expr.get('field'); value=case.get(field)
    if field == 'sex' and value == 'unknown':
        return UNKNOWN
    if value is None:
        if field == 'principal_procedure' and case.get('procedures_complete') is True and op in ('in_set', 'code_descendant_of'):
            return False
        return UNKNOWN
    if op == 'code_descendant_of':
        if isinstance(value, list):
            if any(code in members for code in value):
                return True
            return False if case.get(field + '_complete') is True else UNKNOWN
        return value in members
    if op in ('eq', 'lt', 'lte', 'gt', 'gte'):
        check_comparison_value(field, value)
    if op=='eq': return value==expr['value']
    if op in ('lt','lte','gt','gte'):
        return {'lt':value<expr['value'],'lte':value<=expr['value'],'gt':value>expr['value'],'gte':value>=expr['value']}[op]
    members=sets[expr['set']] if op in ('in_set', 'any_in_set') else None
    if op=='in_set': return value in members
    if op=='any_in_set':
        if not isinstance(value,list): return UNKNOWN
        if any(x in members for x in value):return True
        return UNKNOWN if case.get(field+'_complete') is False else False
    if op=='all_codes_present':
        if not isinstance(value,list):return UNKNOWN
        if all(x in value for x in expr['codes']):return True
        return UNKNOWN if case.get(field+'_complete') is False else False
    raise ValueError('unsupported runtime op: '+op)

def evaluate_rule(rule, case, sets, dictionaries=None):
    value = evaluate(rule['when'], case, sets, dictionaries)
    outcome = 'unknown' if value == UNKNOWN else 'matched' if value else 'not_matched'
    def missing_fields(expr):
        if evaluate(expr, case, sets, dictionaries) != UNKNOWN:
            return []
        if expr['op'] in ('all', 'any'):
            return [path for arg in expr['args'] for path in missing_fields(arg)]
        if expr['op'] == 'not':
            return missing_fields(expr['arg'])
        field = expr.get('field')
        return case.get('_missing_paths', {}).get(field, ['/case/' + field] if field else [])
    missing = sorted(set(missing_fields(rule['when'])))
    return {'rule_id': rule['id'], 'outcome': outcome, 'matched': None if value == UNKNOWN else value,
            'target': rule['action']['target'] if value is True else None, 'missing_paths': missing,
            'source': rule['source'], 'phase': rule['phase']}

def group_rules(rules, case, sets, dictionaries=None):
    """Execute ordered rules and resolve candidates without guessing unknowns."""
    ordered = sorted(enumerate(rules), key=lambda item: (item[1].get('priority', 0), item[0]))
    trace = [evaluate_rule(rule, case, sets, dictionaries) for _, rule in ordered]
    unknown = [event for event in trace if event['outcome'] == 'unknown']
    targets = sorted({event['target'] for event in trace if event['outcome'] == 'matched'})
    if unknown:
        return {'status': 'insufficient_data', 'group': None, 'trace': trace,
                'reason_codes': ['RULE_UNKNOWN'], 'candidates': targets,
                'missing_paths': sorted({p for e in unknown for p in e['missing_paths']})}
    if len(targets) == 1:
        return {'status': 'grouped', 'group': targets[0], 'trace': trace,
                'reason_codes': [], 'candidates': targets, 'missing_paths': []}
    if len(targets) > 1:
        return {'status': 'ambiguous', 'group': None, 'trace': trace,
                'reason_codes': ['MULTIPLE_CANDIDATES'], 'candidates': targets, 'missing_paths': []}
    return {'status': 'ungrouped', 'group': None, 'trace': trace,
            'reason_codes': ['NO_MATCH'], 'candidates': [], 'missing_paths': []}

def build_result(decision, package, case_schema_version='1.0', *, trace_limit=MAX_TRACE_EVENTS):
    check_trace_limit(trace_limit)
    events = decision['trace']
    # Keep matched/unknown events first, then restore original execution order.
    # A truncated trace is explanatory output only; it never drives the decision.
    selected = sorted(sorted(range(len(events)), key=lambda i: (
        events[i]['outcome'] not in ('matched', 'unknown'), i))[:trace_limit])
    trace=[]
    for i in selected:
        event = events[i]
        trace.append({'sequence':i,'rule_id':event['rule_id'],'phase':event.get('phase','runtime'),
                      'outcome':event['outcome'],'matched':event['matched'],'source':event['source'],
                      'evidence':[{'case_path':p,'reason':'required field missing'} for p in event.get('missing_paths',[])],
                      'reason':event['outcome']})
    return {'system':package['system'],'version':package['rule_version'],'package_revision':package['package_revision'],
            'artifact_hash':package['artifact_hash'],'case_schema_version':case_schema_version,'group':decision['group'],
            'status':decision['status'],'reason_codes':decision['reason_codes'],'trace':trace,
            'trace_truncated':len(selected) < len(events),'details':{'candidates':decision['candidates'],'missing_paths':decision['missing_paths'], **decision.get('hierarchy', {}), **decision.get('fact_details', {}),
            **({'trace_summary': {'total': len(events), 'returned': len(selected),
                                 'omitted': len(events) - len(selected), 'reason': 'TRACE_EVENT_LIMIT',
                                 'decision_events_complete': sum(e['outcome'] in ('matched', 'unknown') for e in events)
                                     == sum(events[i]['outcome'] in ('matched', 'unknown') for i in selected)}}
               if len(selected) < len(events) else {}),
            **({'terminal_target':decision['terminal_target']} if 'terminal_target' in decision else {}),
            **({'candidate_resolution':decision['candidate_resolution']} if 'candidate_resolution' in decision else {})}}
