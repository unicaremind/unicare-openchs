"""Synthetic audit mechanics; no assertion of clinical correctness."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

TOOLS=Path(__file__).resolve().parents[1]/'tools/opendrg-analysis'
def module(name):
    spec=importlib.util.spec_from_file_location(name,TOOLS/(name+'.py'))
    value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value


class AnalysisAuditTests(unittest.TestCase):
    def test_trauma_headers_and_operation_case_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)
            rows=[{'system':'DRG','kind':'set_member','source':{'sheet':'集合','row':i},
                   'raw':{'A':name,'B':code}} for i,(name,code) in enumerate([
                       ('DI_Z01','D1'),('DI_Z02','D3'),('OP_ALL','01.x')],2)]
            arrays=[{'id':'set:trauma','values':['头颈部创伤','D1','D2','胸部创伤','D3'],'sources':[]}]
            funcs=[{'group':'MDCZ','kind':'mdc','control':{'body':{'body':[{'declarations':[{'init':{'ref':'set:trauma'}}]}]}}}]
            (p/'code-arrays.jsonl').write_text(json.dumps(arrays[0])+'\n')
            (p/'functions.jsonl').write_text(json.dumps(funcs[0])+'\n')
            (p/'exported-tables.json').write_text(json.dumps({'SS_VALID':{'entries':['01.X']}}))
            result=module('set-audit').audit(rows,p)
            items={r['name']:r for r in result['items']}
            self.assertEqual(items['DI_Z01']['reference_only'],['D2'])
            self.assertEqual(items['DI_Z02']['classification'],'exact_trauma_category')
            self.assertFalse(items['OP_ALL']['exact'])
            self.assertEqual(items['OP_ALL']['workbook_only'],['01.x'])
            self.assertEqual(items['OP_ALL']['reference_only'],['01.X'])

    def test_difference_input_duplicates_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'cases.jsonl';p.write_text('{"id":"a"}\n{"id":"a"}\n')
            with self.assertRaisesRegex(ValueError,'duplicate ids'):
                module('mdce-diff').read(p)
