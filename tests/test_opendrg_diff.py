import json
from pathlib import Path
import sys
import tempfile
import unittest
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('mdce_diff', ROOT/'tools/opendrg-analysis/mdce-diff.py')
mdce_diff = importlib.util.module_from_spec(spec); spec.loader.exec_module(mdce_diff)


class OpenDRGDiffTests(unittest.TestCase):
    def test_full_diff_requires_pinned_artifact_and_classifies_reference_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); package = root/'package'; package.mkdir()
            manifest = {'artifact_hash': 'a'*64}
            (package/'manifest.json').write_text(json.dumps(manifest))
            (package/'rules.jsonl').write_text(json.dumps({'id':'r1','phase':'drg','action':{'target':'G'}})+'\n')
            cases = [{'id':'c1','comparison':'complete','case':{'x':1}},
                     {'id':'c2','comparison':'complete','case':{'x':2}}]
            actual = [{'id':'c1','result':{'artifact_hash':'a'*64,'status':'grouped','group':'G','trace':[{'rule_id':'r1','matched':True}]}},
                      {'id':'c2','result':{'artifact_hash':'a'*64,'status':'ambiguous','group':None,'trace':[]}}]
            reference = [{'id':'c1','source_sha256':'b'*64,'csv_result':{'value':['ok', {'status':'分组成功','drg':'G'}]},'secondary_facts_result':{'value':['ok', {'status':'分组成功','drg':'G'}]}},
                         {'id':'c2','source_sha256':'b'*64,'csv_result':{'value':['ok', {'status':'分组成功','drg':'OTHER'}]},'secondary_facts_result':{'value':['ok', {'status':'分组成功','drg':'OTHER'}]}}]
            for name, values in [('cases.jsonl', cases), ('openchs-results.jsonl', actual), ('reference-results.jsonl', reference)]:
                (root/name).write_text(''.join(json.dumps(v)+'\n' for v in values))
            result = mdce_diff.compare(root, full=True, package=package)
            self.assertEqual(result['adapters']['csv_result']['counts'], {'match': 1, 'difference': 1})
            self.assertEqual(result['coverage']['drg']['reached'], ['G'])
            self.assertFalse(result['production_ready'])
            self.assertFalse(result['official_gold_standard'])

    def test_mixed_package_hashes_and_reference_engines_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); package = root/'package'; package.mkdir()
            (package/'manifest.json').write_text(json.dumps({'artifact_hash':'a'*64}))
            (package/'rules.jsonl').write_text('')
            (root/'cases.jsonl').write_text(json.dumps({'id':'c','case':{},'comparison':'complete'})+'\n')
            (root/'openchs-results.jsonl').write_text(json.dumps({'id':'c','result':{'artifact_hash':'b'*64}})+'\n')
            (root/'reference-results.jsonl').write_text(json.dumps({'id':'c','source_sha256':'x','csv_result':{'error':'x'},'secondary_facts_result':{'error':'x'}})+'\n')
            with self.assertRaisesRegex(ValueError, 'mixed OpenCHS'):
                mdce_diff.compare(root, package=package)


if __name__ == '__main__':
    unittest.main()
