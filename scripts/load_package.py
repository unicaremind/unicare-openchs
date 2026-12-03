"""Read-only rule package integrity checks before execution."""
import json
import hashlib
from datetime import date
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker
from artifact_hash import artifact_hash_from_files
from package_io import read_package_files
from bounded_json import JSONBudget, bounded_json_lines, bounded_json_loads
from validate_package_binding import validate_binding
from runtime import build_result, check_trace_limit, MAX_TRACE_EVENTS
from dip_engine import dominance_graph, group_dip
from case_adapter import adapt_case
from request_io import check_request_object
from code_dictionary import validate_dictionaries, check_dictionary_refs
from dictionary_import import validate_import
from demographic_mapping import validate_package_mapping
from dip_table_compiler import validate_table_policy
from dip_conservative import ConservativeProvider, PROVIDER, referenced as references_conservative
from drg_engine import prepare_drg
from cc_mcc import CCMCCProvider, referenced_facts
from query_icd11_catalog import CODE_SYSTEM as ICD11_SYSTEM, prepare_catalog

REQUIRED = {'manifest.json','semantic-profile.json','rules.jsonl'}
# The pinned full ICD-11 catalog consumes 610,788 structural tokens. It has a
# separate bounded allowance; all other decoded package files still share the
# original 1,000,000-token budget. Per-file/aggregate byte and depth caps remain.
MAX_ICD11_CATALOG_TOKENS = 650_000


class CaseInputError(ValueError):
    """A rejected case, distinct from a package or engine failure."""

def package_sets(value):
    """Validate serialized sets without coercing strings or changing code case."""
    if not isinstance(value, dict) or any(
        not isinstance(name, str) or not name or not isinstance(members, (list, set, frozenset))
        or any(not isinstance(code, str) or not code or code.strip() != code for code in members)
        for name, members in value.items()
    ):
        raise ValueError('invalid package sets')
    return {name: frozenset(members) for name, members in value.items()}


def check_set_refs(expr, sets):
    if not isinstance(expr, dict):
        return
    if expr.get('op') in ('in_set', 'any_in_set', 'count_intersection') and expr.get('set') not in sets:
        raise ValueError('missing package set: ' + str(expr.get('set')))
    for child in expr.get('args', []):
        check_set_refs(child, sets)
    if 'arg' in expr:
        check_set_refs(expr['arg'], sets)


def check_execution_mode(loaded, mode, context):
    if mode not in ('production', 'research'):
        raise ValueError('execution mode must be production or research')
    if mode == 'research':
        return
    manifest = loaded['manifest']
    if manifest['production_ready'] is not True or manifest['status'] != 'verified':
        raise ValueError('production execution requires a verified production-ready package')
    if loaded['profile']['status'] != 'verified':
        raise ValueError('production execution requires a verified semantic profile')
    if loaded.get('icd11_valid_codes') is not None:
        raise ValueError('production execution cannot use research ICD-11 catalog binding')
    if 'demographic-mapping.json' in loaded['file_digests']:
        raise ValueError('production execution cannot use draft demographic mappings')
    if 'dip-table-policy.json' in loaded['file_digests']:
        raise ValueError('production execution cannot use draft DIP table policies')
    if loaded.get('dip_conservative') is not None:
        raise ValueError('production execution cannot use draft DIP conservative policies')
    if loaded.get('cc_mcc_policy_status') == 'draft':
        raise ValueError('production execution cannot use draft CC/MCC policies')
    if 'dictionary-source.json' in loaded['file_digests']:
        # The importer currently verifies internal consistency only. Its source
        # publisher, license and upstream hash remain unverified declarations.
        raise ValueError('production execution cannot use draft dictionary imports')
    check_request_object(context, source='context')
    if not isinstance(context, dict) or set(context) != {'region', 'care_setting', 'reference_date'}:
        raise ValueError('production context requires region, care_setting and reference_date')
    for key in ('region', 'care_setting'):
        if context[key] != manifest[key]:
            raise ValueError('package applicability mismatch: ' + key)
    try:
        reference = date.fromisoformat(context['reference_date'])
        if reference.isoformat() != context['reference_date']:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('invalid production reference_date') from None
    start = date.fromisoformat(manifest['effective_from'])
    end = date.fromisoformat(manifest['effective_until']) if manifest['effective_until'] else None
    if reference < start or (end is not None and reference > end):
        raise ValueError('package not effective on reference_date')


def load_package(path, registered_fact_providers=()):
    files = read_package_files(path)
    missing=sorted(REQUIRED-files.keys())
    if missing: raise ValueError('missing package files: '+', '.join(missing))
    json_budget = JSONBudget()
    def read_json(name):
        return bounded_json_loads(files[name], source=name, budget=json_budget)
    manifest=read_json('manifest.json'); profile=read_json('semantic-profile.json')
    schema=json.loads((Path(__file__).resolve().parents[1]/'schemas/rule-package.schema.json').read_text())
    errors=[e.message for e in Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(manifest)]
    if errors: raise ValueError('invalid manifest: '+'; '.join(errors))
    actual=artifact_hash_from_files(files)
    if manifest.get('artifact_hash') != actual: raise ValueError('artifact_hash mismatch')
    if manifest['effective_from'] and manifest['effective_until'] and manifest['effective_until'] < manifest['effective_from']:
        raise ValueError('invalid package effective interval')
    rules=bounded_json_lines(files['rules.jsonl'], source='rules.jsonl', budget=json_budget)
    errors=validate_binding(manifest, profile, rules, registered_fact_providers)
    if errors: raise ValueError('package binding invalid: '+'; '.join(errors))
    if manifest['semantic_profile'] != profile['profile_id']:
        raise ValueError('package semantic_profile identity mismatch')
    demographic_mapping = read_json('demographic-mapping.json') if 'demographic-mapping.json' in files else None
    if 'demographic-mapping.json' in files and demographic_mapping is None:
        raise ValueError('invalid demographic mapping envelope')
    validate_package_mapping(manifest, rules, demographic_mapping)
    if 'dip-table-policy.json' in files:
        table_policy = read_json('dip-table-policy.json')
        validate_table_policy(table_policy)
        if manifest['system'] != 'DIP' or table_policy['source_sha256'] not in manifest['source_sha256']:
            raise ValueError('DIP table policy source or system mismatch')
    if manifest['system'] == 'DIP':
        # Loading must reject unsupported execution semantics before any case is read.
        dominance_graph(rules, profile)
    sets = package_sets(read_json('sets.json') if 'sets.json' in files else {})
    for rule in rules:
        check_set_refs(rule.get('when', {}), sets)
    icd11_valid_codes = None
    catalog_name = 'icd11-catalog.json'
    if manifest['code_dictionary_systems']['diagnosis'] == ICD11_SYSTEM or catalog_name in files:
        if catalog_name not in files:
            raise ValueError('ICD-11 package requires icd11-catalog.json')
        catalog = bounded_json_loads(files[catalog_name], source=catalog_name,
                                     budget=JSONBudget(max_tokens=MAX_ICD11_CATALOG_TOKENS))
        index = prepare_catalog(catalog,
                                code_system=manifest['code_dictionary_systems']['diagnosis'],
                                version=manifest['code_dictionary_versions']['diagnosis'])
        icd11_valid_codes = frozenset(code for code, row in index.items() if row['valid_code'] is True)
    dictionaries = read_json('dictionaries.json') if 'dictionaries.json' in files else {}
    validate_dictionaries(dictionaries)
    validate_import(files, dictionaries, budget=json_budget)
    for name, dictionary in dictionaries.items():
        if name not in ('diagnosis', 'procedure'):
            raise ValueError('unsupported dictionary namespace: ' + name)
        if manifest['code_dictionary_versions'].get(name) != dictionary['version']:
            raise ValueError('manifest dictionary version mismatch: ' + name)
        if manifest['code_dictionary_systems'][name] != dictionary['code_system']:
            raise ValueError('manifest dictionary code system mismatch: ' + name)
    for rule in rules:
        if 'when' in rule:
            check_dictionary_refs(rule['when'], dictionaries)
    plan = read_json('drg-execution-plan.json') if 'drg-execution-plan.json' in files else None
    if plan is not None:
        if manifest['system'] != 'DRG':
            raise ValueError('DIP package cannot contain a DRG execution plan')
    provider = None
    cc_mcc_policy_status = None
    data_name, policy_name = 'cc-mcc-data.json', 'cc-mcc-policy.json'
    needs_cc = any(referenced_facts(r.get('when', {})) for r in rules)
    if needs_cc or data_name in files or policy_name in files:
        if manifest['system'] != 'DRG':
            raise ValueError('CC/MCC configuration requires a DRG package')
        if data_name not in files or policy_name not in files:
            raise ValueError('CC/MCC execution requires data and explicit policy files')
        if 'drg.cc_mcc' not in profile['fact_providers']:
            raise ValueError('CC/MCC provider must be declared in profile')
        data = read_json(data_name)
        if not isinstance(data, dict) or data.get('source_sha256') not in manifest['source_sha256']:
            raise ValueError('CC/MCC data source is not bound to manifest')
        policy = read_json(policy_name)
        provider = CCMCCProvider(data, policy)
        cc_mcc_policy_status = policy['status']
    conservative = None
    conservative_rules = [r for r in rules if references_conservative(r.get('when', {}))]
    conservative_files = {'dip-conservative-data.json', 'dip-conservative-policy.json'}
    if conservative_rules or PROVIDER in profile['fact_providers'] or conservative_files & files.keys():
        if manifest['system'] != 'DIP' or PROVIDER not in profile['fact_providers']:
            raise ValueError('conservative configuration requires a DIP package and declared provider')
        if not conservative_files <= files.keys():
            raise ValueError('conservative execution requires data and explicit policy files')
        conservative = ConservativeProvider(read_json('dip-conservative-data.json'),
                                            read_json('dip-conservative-policy.json'), dictionaries)
        if conservative.policy['source_sha256'] not in manifest['source_sha256']:
            raise ValueError('conservative policy source is not bound to manifest and rules')
        conservative.validate_rule_sources(rules)
        if (conservative.policy['procedure_code_system'] != manifest['code_dictionary_systems']['procedure']
                or conservative.policy['procedure_code_system_version'] != manifest['code_dictionary_versions']['procedure']):
            raise ValueError('conservative policy dictionary differs from manifest')
    executor = prepare_drg(rules, sets, plan, dictionaries, provider) if plan is not None else None
    return {'manifest':manifest,'profile':profile,'rules':rules,'artifact_hash':actual, 'sets': sets, 'dictionaries': dictionaries, 'drg_plan': plan, 'cc_mcc': provider,
            'drg_executor': executor, 'cc_mcc_policy_status': cc_mcc_policy_status, 'dip_conservative': conservative,
            'icd11_valid_codes': icd11_valid_codes,
            'file_digests': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}

def group_package(path, case, sets=None, registered_fact_providers=(), *, mode='production', context=None,
                  trace_limit=MAX_TRACE_EVENTS):
    loaded=load_package(path, registered_fact_providers)
    return _group_loaded(loaded, case, sets, mode=mode, context=context, trace_limit=trace_limit)


def _group_loaded(loaded, case, sets=None, *, mode='production', context=None, trace_limit=MAX_TRACE_EVENTS):
    """Internal execution over a privately held, validated batch snapshot."""
    check_trace_limit(trace_limit)
    check_execution_mode(loaded, mode, context)
    if sets is not None and package_sets(sets) != loaded['sets']:
        raise ValueError('external sets differ from hashed package sets')
    sets = loaded['sets']
    try:
        facts = adapt_case(case)
    except ValueError as error:
        raise CaseInputError(str(error)) from error
    # Exact/set predicates also depend on a dictionary version, even when no
    # descendant closures are bundled. Never silently mix coding editions.
    for name, version in loaded['manifest']['code_dictionary_versions'].items():
        if (case[name + '_code_system_version'] != version or
                case[name + '_code_system'] != loaded['manifest']['code_dictionary_systems'][name]):
            raise CaseInputError('case dictionary binding mismatch: ' + name)
    valid_codes = loaded.get('icd11_valid_codes')
    if valid_codes is not None and any(code not in valid_codes for code in facts['all_diagnoses']):
        # Do not expose diagnosis values in errors or silently drop invalid secondary codes.
        raise CaseInputError('diagnosis is not a valid code in the bound ICD-11 catalog')
    if loaded['manifest']['system'] == 'DRG':
        if loaded['drg_plan'] is None:
            raise ValueError('DRG execution requires drg-execution-plan.json')
        decision = loaded['drg_executor'](facts)
    else:
        decision = group_dip(loaded['rules'], facts, sets, loaded['profile'], loaded['dictionaries'],
                             conservative_provider=loaded['dip_conservative'])
    result = build_result(decision, loaded['manifest'], loaded['manifest'].get('case_schema_version','1.0'),
                          trace_limit=trace_limit)
    result['details'].update(execution_mode=mode, production_ready=loaded['manifest']['production_ready'])
    return result
