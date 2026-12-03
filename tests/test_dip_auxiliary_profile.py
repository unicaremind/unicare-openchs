import json, sys, tempfile, unittest
from copy import deepcopy
from unittest.mock import patch
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'scripts'))
from profile_dip_auxiliary import profile, verify_rows

class AuxiliaryProfileTests(unittest.TestCase):
    def verify_fixture(self, mutation=None, formula=False):
        sheet = '六、基层病种'
        row = {'id': f'DIP:{sheet}:3', 'system': 'DIP', 'kind': 'rule',
               'source': {'sheet': sheet, 'row': 3, 'workbook': 'fixture.xlsx',
                          'sha256': 'source-hash', 'cells': ['A3', 'B3']},
               'raw': {'A': '1', 'B': 'synthetic'}}
        rows = [deepcopy(row)]
        if mutation:
            mutation(rows)
        def inspect_fixture(workbook, directory):
            cells = [{'sheet': sheet, 'cell': key + '3', 'value': value}
                     for key, value in row['raw'].items()]
            if formula:
                cells[0]['formula'] = '1+0'
            (directory / 'fixture.cells.jsonl').write_text(
                ''.join(json.dumps(cell) + '\n' for cell in cells))
            return {'sha256': 'source-hash'}
        with tempfile.TemporaryDirectory() as directory:
            audit = Path(directory) / 'rows.jsonl'
            audit.write_text(''.join(json.dumps(item) + '\n' for item in rows))
            with patch('profile_dip_auxiliary.inspect', side_effect=inspect_fixture):
                return verify_rows(Path('fixture.xlsx'), audit)

    def test_source_identity_and_coordinates_are_verified(self):
        rows, source_hash = self.verify_fixture()
        self.assertEqual(len(rows), 1)
        self.assertEqual(source_hash, 'source-hash')
        for field, value in [('workbook', 'other.xlsx'), ('sha256', 'forged'),
                             ('cells', ['A3']), ('cells', ['A3', 'B3', 'B3']),
                             ('cells', ['A4', 'B4']), ('row', 4)]:
            with self.subTest(field=field, value=value):
                with self.assertRaisesRegex(ValueError, 'differs'):
                    self.verify_fixture(lambda rows: rows[0]['source'].update({field: value}))
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.verify_fixture(lambda rows: rows[0].update(id='forged'))

    def test_source_coverage_rejects_missing_and_duplicate_rows(self):
        with self.assertRaisesRegex(ValueError, 'coverage differs'):
            self.verify_fixture(lambda rows: rows.clear())
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.verify_fixture(lambda rows: rows.append(deepcopy(rows[0])))

    def test_formula_with_matching_cached_value_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'formulas are unsupported'):
            self.verify_fixture(formula=True)

    @unittest.skipUnless((ROOT/'docs/304d49bda67940e89dd9e401b01ae672.xlsx').exists(), 'requires local DIP workbook')
    def test_profile_covers_all_auxiliary_and_eligibility_rows(self):
        with tempfile.TemporaryDirectory() as d:
            ledger=Path(d)/'ledger.jsonl'; summary=Path(d)/'summary.json'
            result=profile(ROOT/'docs/304d49bda67940e89dd9e401b01ae672.xlsx', ROOT/'docs/rule-analysis/audit/rows.jsonl', ledger)
            self.assertEqual(result['source_rows'], 9157)
            self.assertEqual(result['rule_rows'], 9141)
            self.assertFalse(result['production_ready'])
            self.assertEqual(sum(sum(x.values()) for x in result['counts_by_sheet'].values()), 9157)
            self.assertEqual(len(ledger.read_text().splitlines()), 9157)
            self.assertEqual(result['independent_golden_cases'], 0)
            expected = json.loads((ROOT/'docs/rule-analysis/dip-auxiliary-profile-summary.json').read_text())
            for field in ('source_sha256', 'audit_rows_sha256', 'ledger_sha256', 'counts_by_sheet'):
                with self.subTest(field=field):
                    self.assertEqual(result[field], expected[field])

    @unittest.skipUnless((ROOT/'docs/304d49bda67940e89dd9e401b01ae672.xlsx').exists(), 'requires local DIP workbook')
    def test_verifier_rejects_edited_auxiliary_row(self):
        with (ROOT/'docs/rule-analysis/audit/rows.jsonl').open() as stream:
            rows=[json.loads(x) for x in stream]
        rows=[r for r in rows if r['system']=='DIP' and r['source']['sheet']=='六、基层病种']
        rows[0]['raw']['B']='FABRICATED'
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'rows.jsonl'; path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            with self.assertRaisesRegex(ValueError,'differs'):
                verify_rows(ROOT/'docs/304d49bda67940e89dd9e401b01ae672.xlsx',path)

if __name__=='__main__': unittest.main()
