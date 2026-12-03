"""Explicit synthetic hierarchies test import integrity, not official ICD coverage."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from artifact_hash import artifact_hash, canonical_json
from bounded_json import JSONBudget
from dictionary_import import build, compile_source
from load_package import group_package, load_package

SOURCE_BYTES = (ROOT/'tests/fixtures/dictionary-source.synthetic.json').read_bytes()
CASE = {'principal_diagnosis': 'LEAF', 'diagnosis_code_system': 'synthetic',
        'diagnosis_code_system_version': 'test', 'procedure_code_system': 'synthetic',
        'procedure_code_system_version': 'test'}


class DictionaryImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = json.loads(SOURCE_BYTES)
        self.input = self.root/'input'
        self.input.mkdir()
        (self.input/'dictionary-source.json').write_bytes(SOURCE_BYTES)
        self.output = self.root/'output'

    def compile(self, source=None):
        return compile_source(canonical_json(self.source if source is None else source))

    def package(self, system='DIP'):
        build(self.input, self.output)
        manifest = json.loads((ROOT/'tests/fixtures/draft-package.json').read_text())
        manifest.update(system=system, semantic_profile='synthetic',
                        code_dictionary_systems={'diagnosis': 'synthetic', 'procedure': 'synthetic'},
                        code_dictionary_versions={'diagnosis': 'test', 'procedure': 'test'})
        profile = {'profile_id': 'synthetic', 'system': system, 'version': '3.0',
                   'dictionary_match': 'descendant', 'count_mode': 'unique_codes', 'unknown_policy': 'block',
                   'default_rule_policy': 'explicit_last', 'entry_policy': 'ordered_first_match',
                   'procedure_views': ['original'], 'phases': ['early'], 'coverage_edges': [],
                   'fact_providers': [], 'evidence': ['synthetic-only'], 'status': 'draft'}
        rule = json.loads((ROOT/'tests/fixtures/synthetic-ir.json').read_text())
        rule.update(system=system, phase='early', parent=None,
                    when={'op': 'code_descendant_of', 'field': 'principal_diagnosis',
                          'code': 'ROOT', 'dictionary': 'diagnosis'})
        rules = [rule]
        if system == 'DRG':
            profile['phases'] = ['mdc', 'adrg', 'drg']
            profile['fact_providers'] = ['drg.cc_mcc']
            rules = [dict(deepcopy(rule), id=name, phase=phase, parent=parent,
                          when=rule['when'] if parent is None else {'op': 'literal', 'value': True},
                          action={'type': 'candidate', 'target': name})
                     for name, phase, parent in [('M', 'mdc', None), ('A', 'adrg', 'M'), ('G', 'drg', 'A')]]
            (self.output/'drg-execution-plan.json').write_text(json.dumps({
                'selection': 'ordered_first_match', 'no_adrg_match': 'stop', 'default_drg_rule_ids': ['G']}))
        for name, value in [('manifest.json', manifest), ('semantic-profile.json', profile)]:
            (self.output/name).write_text(json.dumps(value))
        (self.output/'rules.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rules))
        self.rehash()

    def rehash(self):
        path = self.output/'manifest.json'
        manifest = json.loads(path.read_text())
        manifest['artifact_hash'] = artifact_hash(self.output)
        path.write_text(json.dumps(manifest))

    def test_diamond_exact_closures_and_no_prefix_inference(self):
        dictionaries, report = compile_source(SOURCE_BYTES)
        self.assertEqual(dictionaries['diagnosis']['closures'], {
            'ROOT': ['LEAF', 'LEFT', 'RIGHT', 'ROOT'], 'LEFT': ['LEAF', 'LEFT'],
            'RIGHT': ['LEAF', 'RIGHT'], 'LEAF': ['LEAF'], 'ROOT.unrelated': ['ROOT.unrelated']})
        self.assertEqual(report['counts']['diagnosis'], {'nodes': 5, 'edges': 4, 'closure_pairs': 10})
        self.assertEqual(report['source_sha256'], hashlib.sha256(SOURCE_BYTES).hexdigest())
        self.assertFalse(report['production_ready'])
        self.assertFalse(report['upstream_content_verified'])
        self.source['dictionaries']['diagnosis']['nodes'].reverse()
        changed, changed_report = self.compile()
        self.assertEqual(changed, dictionaries)
        self.assertEqual(changed_report['dictionaries_sha256'], report['dictionaries_sha256'])
        self.assertNotEqual(changed_report['source_sha256'], report['source_sha256'])

    def test_invalid_graphs_and_unsupported_lifecycle_fail_closed(self):
        original = deepcopy(self.source)
        for change, message in [('duplicate', 'duplicate dictionary code'), ('missing', 'missing dictionary parent'),
                                ('self', 'cycle'), ('cycle', 'cycle')]:
            self.source = deepcopy(original)
            nodes = self.source['dictionaries']['diagnosis']['nodes']
            if change == 'duplicate': nodes.append(deepcopy(nodes[0]))
            if change == 'missing': nodes[1]['parents'] = ['MISSING']
            if change == 'self': nodes[0]['parents'] = ['ROOT']
            if change == 'cycle': nodes[0]['parents'] = ['LEAF']
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                self.compile()

    def test_lifecycle_metadata_is_bound_and_kept_out_of_execution_semantics(self):
        self.source['dictionaries']['diagnosis']['nodes'][3].update(
            status='retired', replaced_by=['ROOT'], effective_from='2020-01-01',
            effective_until='2025-01-01')
        dictionaries, report = self.compile()
        lifecycle = dictionaries['diagnosis']['lifecycle']
        self.assertEqual(lifecycle['LEAF']['status'], 'retired')
        self.assertEqual(lifecycle['LEAF']['replaced_by'], ['ROOT'])
        self.assertEqual(report['counts']['diagnosis']['lifecycle_nodes'], 1)
        self.assertEqual(set(dictionaries['diagnosis']['closures']), set(lifecycle))

        for change, message in [
                ({'status': 'active', 'replaced_by': ['ROOT']}, 'active dictionary node'),
                ({'status': 'retired', 'replaced_by': ['MISSING']}, 'missing dictionary replacement'),
                ({'status': 'retired', 'replaced_by': ['LEAF']}, 'cannot replace itself'),
                ({'status': 'retired', 'effective_from': '2026-01-01',
                  'effective_until': '2025-01-01'}, 'invalid dictionary effective interval')]:
            source = deepcopy(self.source)
            source['dictionaries']['diagnosis']['nodes'][3].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                self.compile(source)

        source = deepcopy(self.source)
        nodes = source['dictionaries']['diagnosis']['nodes']
        nodes[3].update(status='retired', replaced_by=['ROOT'])
        nodes[0].update(status='retired', replaced_by=['LEAF'])
        with self.assertRaisesRegex(ValueError, 'replacement contains a cycle'):
            self.compile(source)

    def test_missing_provenance_coordinates_or_duplicate_json_are_rejected(self):
        for field in ('publisher', 'release', 'license', 'upstream_sha256'):
            source = deepcopy(self.source)
            del source['dictionaries']['diagnosis']['provenance'][field]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'invalid dictionary source'):
                self.compile(source)
        self.source['dictionaries']['diagnosis']['nodes'][0]['source_coordinates'] = []
        with self.assertRaisesRegex(ValueError, 'invalid dictionary source'):
            self.compile()
        with self.assertRaisesRegex(ValueError, 'duplicate object key'):
            compile_source(b'{"format_version":"1.0","format_version":"1.0"}')

    def test_graph_and_decoding_budgets_are_enforced(self):
        for limit, value in [('MAX_NODES', 4), ('MAX_EDGES', 3), ('MAX_CLOSURE_PAIRS', 9),
                             ('MAX_GRAPH_VISITS', 1), ('MAX_FILE_BYTES', 10)]:
            with self.subTest(limit=limit), patch('dictionary_import.' + limit, value):
                with self.assertRaises(ValueError):
                    self.compile()
        with self.assertRaisesRegex(ValueError, 'JSON resource limit'):
            compile_source(SOURCE_BYTES, budget=JSONBudget(max_tokens=10))
        # The graph budget covers both namespaces, not each one independently.
        self.source['dictionaries']['procedure'] = deepcopy(self.source['dictionaries']['diagnosis'])
        with patch('dictionary_import.MAX_NODES', 9), self.assertRaisesRegex(ValueError, 'nodes or edges'):
            self.compile()

    def test_deep_chain_is_iterative(self):
        self.source['dictionaries']['diagnosis']['nodes'] = [
            {'code': str(i), 'parents': [str(i-1)] if i else [], 'source_coordinates': [f'row:{i}']}
            for i in range(1100)]
        dictionaries, report = self.compile()
        self.assertEqual(len(dictionaries['diagnosis']['closures']['0']), 1100)
        self.assertEqual(report['counts']['diagnosis']['closure_pairs'], 1100*1101//2)

    def test_expansion_cannot_exceed_output_byte_limit(self):
        self.source['dictionaries']['diagnosis']['nodes'] = [
            {'code': 'long-code-' + str(i), 'parents': ['long-code-' + str(i-1)] if i else [],
             'source_coordinates': [f'row:{i}']} for i in range(100)]
        data = canonical_json(self.source)
        with patch('dictionary_import.MAX_FILE_BYTES', len(data)+100):
            with self.assertRaisesRegex(ValueError, 'output bytes'):
                compile_source(data)

    def test_cli_preserves_source_and_refuses_overwrite(self):
        command = [sys.executable, str(ROOT/'scripts/dictionary_import.py'), str(self.input), str(self.output)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads(result.stdout)['production_ready'])
        original = {p.name: p.read_bytes() for p in self.output.iterdir()}
        self.assertEqual(original['dictionary-source.json'], SOURCE_BYTES)
        with self.assertRaises(FileExistsError):
            build(self.input, self.output)
        self.assertEqual(original, {p.name: p.read_bytes() for p in self.output.iterdir()})
        with self.assertRaisesRegex(ValueError, 'only dictionary-source'):
            build(self.root, self.root/'invalid')

    def test_imported_closures_reach_both_real_package_engines(self):
        for system in ('DRG', 'DIP'):
            self.output = self.root/system
            self.package(system)
            providers = ['drg.cc_mcc'] if system == 'DRG' else []
            self.assertEqual(group_package(self.output, CASE, mode='research',
                                           registered_fact_providers=providers)['status'], 'grouped')
            self.assertEqual(group_package(self.output, dict(CASE, principal_diagnosis='ROOT.unrelated'),
                                           mode='research', registered_fact_providers=providers)['status'], 'ungrouped')

    def test_rehashed_tampered_closures_cannot_override_source(self):
        self.package()
        path = self.output/'dictionaries.json'
        dictionaries = json.loads(path.read_text())
        dictionaries['diagnosis']['closures']['ROOT'].append('ROOT.unrelated')
        path.write_bytes(canonical_json(dictionaries)+b'\n')
        self.rehash()
        with self.assertRaisesRegex(ValueError, 'closures differ from explicit source'):
            group_package(self.output, CASE, mode='research')

    def test_import_cannot_be_promoted_by_manifest_flags(self):
        self.package()
        path = self.output/'manifest.json'
        manifest = json.loads(path.read_text())
        manifest.update(status='verified', production_ready=True, effective_from='2026-09-01',
                        review_evidence=['synthetic-only'], code_license='synthetic', rules_license='synthetic')
        manifest['gates'] = {key: True for key in manifest['gates']}
        path.write_text(json.dumps(manifest))
        profile_path = self.output/'semantic-profile.json'
        profile = json.loads(profile_path.read_text())
        profile['status'] = 'verified'
        profile_path.write_text(json.dumps(profile))
        self.rehash()
        with self.assertRaisesRegex(ValueError, 'cannot use draft dictionary imports'):
            group_package(self.output, CASE, context={
                'region': manifest['region'], 'care_setting': manifest['care_setting'],
                'reference_date': '2026-09-16'})

    def test_invalid_source_never_creates_output_and_symlinks_are_rejected(self):
        (self.input/'dictionary-source.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'invalid dictionary source'):
            build(self.input, self.output)
        self.assertFalse(self.output.exists())
        (self.input/'dictionary-source.json').unlink()
        original = self.root/'original.json'
        original.write_bytes(SOURCE_BYTES)
        (self.input/'dictionary-source.json').symlink_to(original)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            build(self.input, self.output)
        self.assertFalse(self.output.exists())

    def test_source_report_and_output_bytes_are_bound(self):
        self.package()
        paths = [self.output/name for name in ('dictionary-source.json', 'dictionary-import-report.json', 'dictionaries.json')]
        originals = {path: path.read_bytes() for path in paths}
        for path in paths:
            path.write_bytes(originals[path]+b' ')
            self.rehash()
            if path.name != 'dictionary-import-report.json':
                with self.subTest(file=path.name), self.assertRaisesRegex(ValueError, 'mismatch'):
                    load_package(self.output)
            path.write_bytes(originals[path])
        report_path = self.output/'dictionary-import-report.json'
        report = json.loads(report_path.read_text())
        report['production_ready'] = True
        report_path.write_text(json.dumps(report))
        self.rehash()
        with self.assertRaisesRegex(ValueError, 'report mismatch'):
            load_package(self.output)
        for path in paths:
            path.write_bytes(originals[path])
        for path in paths:
            path.unlink()
            self.rehash()
            with self.subTest(missing=path.name), self.assertRaisesRegex(ValueError, 'requires source, dictionaries and report'):
                load_package(self.output)
            path.write_bytes(originals[path])


if __name__ == '__main__':
    unittest.main()
