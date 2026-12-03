"""Compile explicitly supplied hierarchy snapshots; never certify official content."""
import argparse
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
from pathlib import Path
from datetime import date

from jsonschema import Draft202012Validator

from artifact_hash import canonical_json
from bounded_json import JSONBudget, bounded_json_loads
from package_io import MAX_FILE_BYTES, read_package_files

SCHEMA = json.loads((Path(__file__).resolve().parents[1] /
                     'schemas/dictionary-source.schema.json').read_text())
VALIDATOR = Draft202012Validator(SCHEMA)
MAX_NODES = 100_000
MAX_EDGES = 200_000
MAX_CLOSURE_PAIRS = 1_000_000
MAX_GRAPH_VISITS = 5_000_000
IMPORT_FILES = {'dictionary-source.json', 'dictionaries.json', 'dictionary-import-report.json'}


def compile_source(data, *, budget=None):
    """Validate bounded JSON bytes and expand only explicit parent edges, iteratively."""
    if not isinstance(data, bytes) or len(data) > MAX_FILE_BYTES:
        raise ValueError('dictionary source requires bounded bytes')
    source = bounded_json_loads(data, source='dictionary-source.json', budget=budget)
    error = next(VALIDATOR.iter_errors(source), None)
    if error is not None:
        raise ValueError('invalid dictionary source: ' + error.message)
    output, counts = {}, {}
    total_nodes = total_edges = total_pairs = visits = member_bytes = 0
    for namespace, dictionary in sorted(source['dictionaries'].items()):
        nodes = dictionary['nodes']
        total_nodes += len(nodes)
        total_edges += sum(len(node['parents']) for node in nodes)
        if total_nodes > MAX_NODES or total_edges > MAX_EDGES:
            raise ValueError('dictionary graph resource limit exceeded: nodes or edges')
        children = {}
        lifecycle = {}
        for node in nodes:
            code = node['code']
            if code in children:
                raise ValueError('duplicate dictionary code: ' + namespace + '/' + code)
            children[code] = set()
            status = node.get('status', 'active')
            replaced_by = node.get('replaced_by', [])
            start, end = node.get('effective_from'), node.get('effective_until')
            if start is not None:
                try:
                    date.fromisoformat(start)
                except ValueError:
                    raise ValueError('invalid dictionary effective_from: ' + namespace + '/' + code) from None
            if end is not None:
                try:
                    date.fromisoformat(end)
                except ValueError:
                    raise ValueError('invalid dictionary effective_until: ' + namespace + '/' + code) from None
            if start and end and end < start:
                raise ValueError('invalid dictionary effective interval: ' + namespace + '/' + code)
            if status == 'active' and replaced_by:
                raise ValueError('active dictionary node cannot declare replacements: ' + namespace + '/' + code)
            lifecycle[code] = {'status': status, 'replaced_by': list(replaced_by),
                               'effective_from': start, 'effective_until': end}
        for node in nodes:
            for parent in node['parents']:
                if parent not in children:
                    raise ValueError('missing dictionary parent: ' + namespace + '/' + parent)
                children[parent].add(node['code'])
            for replacement in node.get('replaced_by', []):
                if replacement not in children:
                    raise ValueError('missing dictionary replacement: ' + namespace + '/' + replacement)
                if replacement == node['code']:
                    raise ValueError('dictionary node cannot replace itself: ' + namespace + '/' + replacement)
        replacement_edges = {code: tuple(item['replaced_by']) for code, item in lifecycle.items()}
        visiting, visited = set(), set()

        def visit_replacements(code):
            if code in visiting:
                raise ValueError('dictionary replacement contains a cycle: ' + namespace)
            if code in visited:
                return
            visiting.add(code)
            for replacement in replacement_edges[code]:
                visit_replacements(replacement)
            visiting.remove(code)
            visited.add(code)

        for code in replacement_edges:
            visit_replacements(code)
        try:
            # Values are dependencies: leaves precede parents in this order.
            order = list(TopologicalSorter(children).static_order())
        except CycleError:
            raise ValueError('dictionary hierarchy contains a cycle: ' + namespace) from None
        closures = {}
        code_bytes = {code: len(canonical_json(code)) + 1 for code in children}
        namespace_pairs = 0
        for code in order:
            members = {code}
            total_pairs += 1
            member_bytes += code_bytes[code]
            if member_bytes > MAX_FILE_BYTES:
                raise ValueError('dictionary resource limit exceeded: output bytes')
            if total_pairs > MAX_CLOSURE_PAIRS:
                raise ValueError('dictionary graph resource limit exceeded: closure pairs')
            for child in children[code]:
                for descendant in closures[child]:
                    visits += 1
                    if visits > MAX_GRAPH_VISITS:
                        raise ValueError('dictionary graph resource limit exceeded: visits')
                    if descendant not in members:
                        total_pairs += 1
                        if total_pairs > MAX_CLOSURE_PAIRS:
                            raise ValueError('dictionary graph resource limit exceeded: closure pairs')
                        member_bytes += code_bytes[descendant]
                        if member_bytes > MAX_FILE_BYTES:
                            raise ValueError('dictionary resource limit exceeded: output bytes')
                        members.add(descendant)
            namespace_pairs += len(members)
            closures[code] = members
        output[namespace] = {'code_system': dictionary['code_system'], 'version': dictionary['version'],
                             'closures': {code: sorted(closures[code]) for code in sorted(closures)}}
        if any(item != {'status': 'active', 'replaced_by': [],
                        'effective_from': None, 'effective_until': None}
               for item in lifecycle.values()):
            output[namespace]['lifecycle'] = {code: lifecycle[code] for code in sorted(lifecycle)}
        counts[namespace] = {'nodes': len(nodes), 'edges': sum(len(n['parents']) for n in nodes),
                             'closure_pairs': namespace_pairs}
        lifecycle_nodes = sum(item != {'status': 'active', 'replaced_by': [],
                                       'effective_from': None, 'effective_until': None}
                              for item in lifecycle.values())
        if lifecycle_nodes:
            counts[namespace]['lifecycle_nodes'] = lifecycle_nodes
    encoded = canonical_json(output) + b'\n'
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError('dictionary resource limit exceeded: output bytes')
    # Ensure the exported file can itself be decoded under package JSON limits.
    bounded_json_loads(encoded, source='dictionaries.json')
    report = {'format_version': '1.0', 'status': 'draft', 'production_ready': False,
              'official_identity_verified': False, 'upstream_content_verified': False,
              'source_sha256': hashlib.sha256(data).hexdigest(),
              'dictionaries_sha256': hashlib.sha256(encoded).hexdigest(), 'counts': counts}
    return output, report


def validate_import(files, dictionaries, *, budget):
    """Recompute imported closures from the same hashed package snapshot."""
    if not ({'dictionary-source.json', 'dictionary-import-report.json'} & files.keys()):
        return
    if not IMPORT_FILES <= files.keys():
        raise ValueError('dictionary import requires source, dictionaries and report')
    expected, report = compile_source(files['dictionary-source.json'], budget=budget)
    if expected != dictionaries:
        raise ValueError('dictionary closures differ from explicit source hierarchy')
    actual_report = bounded_json_loads(files['dictionary-import-report.json'],
                                      source='dictionary-import-report.json', budget=budget)
    if canonical_json(actual_report) != canonical_json(report):
        raise ValueError('dictionary import report mismatch')
    if hashlib.sha256(files['dictionaries.json']).hexdigest() != report['dictionaries_sha256']:
        raise ValueError('dictionary import output bytes mismatch')


def build(input_directory, output_directory):
    files = read_package_files(input_directory)
    if set(files) != {'dictionary-source.json'}:
        raise ValueError('dictionary input directory must contain only dictionary-source.json')
    # Match the aggregate decoding budget that load_package uses for these files.
    budget = JSONBudget()
    dictionaries, report = compile_source(files['dictionary-source.json'], budget=budget)
    output = {'dictionary-source.json': files['dictionary-source.json'],
              'dictionaries.json': canonical_json(dictionaries) + b'\n',
              'dictionary-import-report.json': canonical_json(report) + b'\n'}
    for name in ('dictionaries.json', 'dictionary-import-report.json'):
        bounded_json_loads(output[name], source=name, budget=budget)
    destination = Path(output_directory)
    # A fresh directory prevents replacing an existing package or prior evidence.
    destination.mkdir(parents=True, exist_ok=False)
    for name, content in output.items():
        (destination/name).write_bytes(content)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input_directory')
    parser.add_argument('output_directory')
    args = parser.parse_args()
    print(json.dumps(build(args.input_directory, args.output_directory), sort_keys=True))


if __name__ == '__main__':
    main()
