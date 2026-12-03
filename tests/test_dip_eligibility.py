import json,sys,tempfile,unittest
from copy import deepcopy
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'scripts'))
from dip_eligibility import compile_eligibility
from compile_rules import compile_report
from build_draft_package import build
class T(unittest.TestCase):
 def test_rows(self):
  with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as f: rows=[json.loads(x) for x in f if '五、不纳入分组的主要诊断' in x and 'eligibility_rule' in x]
  self.assertEqual(len(rows),4742); self.assertEqual(compile_eligibility(rows[0])['decision'],'candidate')
 def test_range_rejected(self):
  r={'system':'DIP','kind':'eligibility_rule','id':'x','source':{'sheet':'五、不纳入分组的主要诊断'},'raw':{'A':'A15-A16'}}
  self.assertEqual(compile_eligibility(r)['decision'],'not_lowered')
 def fixture(self, code='A00.000'):
  sheet='五、不纳入分组的主要诊断'
  return {'system':'DIP','kind':'eligibility_rule','id':f'DIP:{sheet}:4',
          'source':{'sheet':sheet,'row':4,'cells':['A4','B4'],'sha256':'synthetic','workbook':'synthetic.xlsx'},
          'raw':{'A':code,'B':'synthetic label'},'diagnostics':[]}
 def test_hash_is_stable_under_key_reordering_and_binds_notes(self):
  row=self.fixture(); original=compile_eligibility(row)
  row['raw']=dict(reversed(list(row['raw'].items())))
  self.assertEqual(original['source_row_sha256'],compile_eligibility(row)['source_row_sha256'])
  row['raw']['B']='changed label'
  self.assertNotEqual(original['source_row_sha256'],compile_eligibility(row)['source_row_sha256'])
  self.assertEqual(original['raw']['B'],'synthetic label')
 def test_unsupported_expressions_and_columns_have_reasons(self):
  for code in ('','A15-A16','A00|A01','A00+','A00*','A00+A01*','INVALID'):
   with self.subTest(code=code):
    result=compile_eligibility(self.fixture(code))
    self.assertEqual(result['decision'],'not_lowered')
    self.assertIn('reason_code',result)
    self.assertNotIn('ir',result)
  row=self.fixture(); row['raw']['D']='unreviewed condition'
  self.assertEqual(compile_eligibility(row)['reason_code'],'E_DIP_ELIGIBILITY_SHAPE')
 def test_report_and_review_export_preserve_unresolved_eligibility(self):
  with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
   procedure=next(json.loads(line) for line in stream
                  if '五、不纳入分组的主要手术操作' in line and 'eligibility_rule' in line)
  unknown=deepcopy(self.fixture()); unknown['source']['sheet']='unsupported eligibility'
  rows=[self.fixture(),procedure,unknown,self.fixture('A15-A16')]
  rows[-1]['id']+=':range'
  with tempfile.TemporaryDirectory() as directory:
   path=Path(directory)
   (path/'rows.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in rows))
   report=compile_report(path)
   self.assertEqual(len(report['dip_eligibility_coverage']),4)
   self.assertEqual(report['dip_eligibility_coverage'][2]['reason_code'],'E_DIP_ELIGIBILITY_SHEET')
   self.assertGreaterEqual(report['blocker_count'],4)
   self.assertEqual(report['lowered_candidates'],[])
   built=build(path,path/'review')
   self.assertFalse(built['production_ready'])
   self.assertEqual(built['rules'],0)
   exported=[json.loads(line) for line in (path/'review/dip-eligibility-coverage.jsonl').read_text().splitlines()]
   self.assertEqual(exported,report['dip_eligibility_coverage'])
   self.assertEqual(exported[1]['raw']['C'],procedure['raw']['C'])
   self.assertTrue(all(item['action_policy']=='unresolved' for item in exported))
   self.assertEqual((path/'review/rules.jsonl').read_text(),'')
if __name__=='__main__':unittest.main()
