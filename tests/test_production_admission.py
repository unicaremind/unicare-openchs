import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from artifact_hash import artifact_hash
from production_admission import check_production_admission


class ProductionAdmissionTests(unittest.TestCase):
    def package(self):
        directory = tempfile.TemporaryDirectory()
        path = Path(directory.name)
        for name in ("manifest.json", "semantic-profile.json", "rules.jsonl", "sets.json"):
            source = ROOT / "tests" / "fixtures" / ("synthetic-ir.json" if name == "rules.jsonl" else "draft-package.json")
            if name == "rules.jsonl":
                path.joinpath(name).write_text(json.dumps(dict(json.loads(source.read_text()), system="DIP", phase="early", parent=None)) + "\n")
            elif name == "sets.json":
                path.joinpath(name).write_text(json.dumps({"synthetic-operations": ["P"]}))
            else:
                value = json.loads(source.read_text())
                if name == "semantic-profile.json":
                    value = {"profile_id": "synthetic", "system": "DIP", "version": "3.0",
                             "dictionary_match": "exact", "count_mode": "unique_codes",
                             "unknown_policy": "block", "default_rule_policy": "explicit_last",
                             "entry_policy": "profile_defined", "procedure_views": ["original"],
                             "phases": ["early"], "coverage_edges": [], "fact_providers": [],
                             "evidence": ["synthetic"], "status": "verified"}
                if name == "manifest.json":
                    value.update(semantic_profile="synthetic", status="verified", production_ready=True,
                                 region="synthetic", care_setting="synthetic", effective_from="2026-09-01",
                                 effective_until="2026-09-30", review_evidence=["review"],
                                 code_license="Apache-2.0", rules_license="source")
                    value["gates"] = {key: True for key in value["gates"]}
                path.joinpath(name).write_text(json.dumps(value))
        manifest = json.loads(path.joinpath("manifest.json").read_text())
        manifest["artifact_hash"] = artifact_hash(path)
        path.joinpath("manifest.json").write_text(json.dumps(manifest))
        return directory, path

    def bundle(self):
        import hashlib
        from validate_cases import validate_cases
        holder, package = self.package()
        self.addCleanup(holder.cleanup)
        evidence_holder = tempfile.TemporaryDirectory()
        self.addCleanup(evidence_holder.cleanup)
        evidence = Path(evidence_holder.name)
        manifest = json.loads((package / 'manifest.json').read_text())
        case = {'principal_diagnosis': 'A09.0', 'principal_procedure': 'P',
                'diagnosis_code_system': 'unverified', 'diagnosis_code_system_version': 'unverified',
                'procedure_code_system': 'unverified', 'procedure_code_system_version': 'unverified'}
        # Test-only simulated review metadata, never a clinical golden case.
        record = {'review_status': 'reviewed', 'case': case,
                  'artifact_hash': manifest['artifact_hash'],
                  'code_dictionary_systems': manifest['code_dictionary_systems'],
                  'code_dictionary_versions': manifest['code_dictionary_versions'],
                  'provenance': 'expert_review', 'deidentified': True, 'allowed_use': 'test-only',
                  'reviewer': 'test-reviewer', 'evidence': ['test-only'],
                  'expected': {'system': 'DIP', 'status': 'grouped', 'group': 'synthetic-group',
                               'candidates': ['synthetic-group'], 'reason_codes': [], 'missing_paths': []}}
        (evidence / 'golden-cases.jsonl').write_text(json.dumps(record) + '\n')
        report = validate_cases(package, evidence / 'golden-cases.jsonl', mode='research')
        (evidence / 'validation-report.json').write_text(json.dumps(report))
        approval = {'status': 'approved', 'system': 'DIP', 'package_revision': manifest['package_revision'],
                    'artifact_hash': manifest['artifact_hash'], 'independent_golden_cases': 1,
                    'reviewer_ids': ['test-reviewer'], 'approved_at': '2026-09-19'}
        for key, file in [('golden_cases_sha256', 'golden-cases.jsonl'),
                          ('verification_sha256', 'validation-report.json')]:
            approval[key] = hashlib.sha256((evidence / file).read_bytes()).hexdigest()
        (evidence / 'verification.json').write_text(json.dumps(approval))
        return package, evidence

    def rebind(self, evidence):
        import hashlib
        approval = json.loads((evidence / 'verification.json').read_text())
        for key, file in [('golden_cases_sha256', 'golden-cases.jsonl'),
                          ('verification_sha256', 'validation-report.json')]:
            approval[key] = hashlib.sha256((evidence / file).read_bytes()).hexdigest()
        (evidence / 'verification.json').write_text(json.dumps(approval))

    def test_missing_evidence_blocks(self):
        holder, path = self.package()
        self.addCleanup(holder.cleanup)
        report = check_production_admission(path)
        self.assertFalse(report['admitted'])
        self.assertIn('detached evidence directory is required', report['blockers'])

    def test_real_validator_report_is_consistent_but_not_authorized(self):
        package, evidence = self.bundle()
        before = artifact_hash(package)
        report = check_production_admission(package, evidence_dir=evidence)
        self.assertTrue(report['evidence_consistent'], report)
        self.assertEqual(report['replay'], {'complete': True, 'passed': 1, 'failed': 0, 'errors': 0})
        self.assertFalse(report['admitted'])
        self.assertFalse(report['evidence_authenticity_verified'])
        self.assertEqual(artifact_hash(package), before)
        self.assertEqual(report['blockers'], ['trusted release approval is not implemented'])

    def test_tampering_is_rejected_without_echoing_clinical_data(self):
        package, evidence = self.bundle()
        (evidence / 'golden-cases.jsonl').write_text('SECRET_CLINICAL_TEXT')
        report = check_production_admission(package, evidence_dir=evidence)
        self.assertFalse(report['evidence_consistent'])
        self.assertNotIn('SECRET_CLINICAL_TEXT', json.dumps(report))

    def test_rehashed_inconsistent_reports_are_rejected(self):
        for mutation in ['package', 'engine', 'failed', 'boolean_count', 'pending', 'line', 'incomplete']:
            with self.subTest(mutation=mutation):
                package, evidence = self.bundle()
                path = evidence / 'validation-report.json'
                report = json.loads(path.read_text())
                if mutation == 'package': report['artifact_hash'] = '0' * 64
                if mutation == 'engine': report['execution_identity']['source_sha256'] = '0' * 64
                if mutation == 'failed': report['records'][0]['passed'] = False
                if mutation == 'boolean_count': report['counts']['reviewed'] = True
                if mutation == 'pending': report['counts']['pending'] = 1
                if mutation == 'line': report['records'][0]['line'] = 2
                if mutation == 'incomplete': report['complete'] = False
                path.write_text(json.dumps(report)); self.rebind(evidence)
                self.assertFalse(check_production_admission(package, evidence_dir=evidence)['evidence_consistent'])

    def test_synthetic_duplicate_and_wrong_binding_cases_rejected(self):
        import hashlib
        for mutation in ['synthetic', 'duplicate', 'package', 'reviewer', 'dictionary']:
            with self.subTest(mutation=mutation):
                package, evidence = self.bundle()
                path = evidence / 'golden-cases.jsonl'
                record = json.loads(path.read_text())
                if mutation == 'synthetic':
                    record.update(review_status='synthetic', provenance='synthetic')
                if mutation == 'package': record['artifact_hash'] = '0' * 64
                if mutation == 'reviewer': record['reviewer'] = 'unlisted'
                if mutation == 'dictionary': record['code_dictionary_versions']['diagnosis'] = 'other'
                path.write_text((json.dumps(record) + '\n') * (2 if mutation == 'duplicate' else 1))
                report_path = evidence / 'validation-report.json'
                report = json.loads(report_path.read_text())
                report['cases_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
                report_path.write_text(json.dumps(report)); self.rebind(evidence)
                self.assertFalse(check_production_admission(package, evidence_dir=evidence)['evidence_consistent'])

    def test_fabricated_pass_report_fails_real_replay(self):
        import hashlib
        package, evidence = self.bundle()
        path = evidence / 'golden-cases.jsonl'
        record = json.loads(path.read_text())
        record['expected']['group'] = 'fabricated-group'
        path.write_text(json.dumps(record) + '\n')
        report_path = evidence / 'validation-report.json'
        report = json.loads(report_path.read_text())
        report['cases_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
        # Keep the fabricated all-passed report and update every declared hash.
        report_path.write_text(json.dumps(report))
        self.rebind(evidence)
        result = check_production_admission(package, evidence_dir=evidence)
        self.assertFalse(result['evidence_consistent'])
        self.assertEqual(result['replay'], {'complete': True, 'passed': 0, 'failed': 1, 'errors': 0})

    def test_replay_errors_are_counted_without_clinical_details(self):
        from unittest.mock import patch
        package, evidence = self.bundle()
        with patch('production_admission._group_loaded', side_effect=RuntimeError('SECRET_CLINICAL_TEXT')):
            report = check_production_admission(package, evidence_dir=evidence)
        self.assertFalse(report['admitted'])
        self.assertEqual(report['replay']['errors'], 1)
        self.assertNotIn('SECRET_CLINICAL_TEXT', json.dumps(report))

    def test_replay_holds_validated_snapshot_despite_disk_changes(self):
        from production_admission import _group_loaded
        from unittest.mock import patch
        package, evidence = self.bundle()
        def replay(loaded, case, **kwargs):
            (evidence / 'golden-cases.jsonl').write_text('replaced')
            (package / 'rules.jsonl').write_text('replaced')
            return _group_loaded(loaded, case, **kwargs)
        with patch('production_admission._group_loaded', side_effect=replay):
            report = check_production_admission(package, evidence_dir=evidence)
        self.assertTrue(report['evidence_consistent'], report)
        self.assertEqual(report['replay']['passed'], 1)

    def test_http_uses_detached_evidence_and_cannot_self_authorize(self):
        from openchs_http import OpenCHSService, RequestError
        from unittest.mock import patch
        package, evidence = self.bundle()
        service = OpenCHSService(package, evidence_dir=evidence)
        self.assertTrue(service.production_admission['evidence_consistent'])
        manifest = service.manifest
        request = {'system': 'DIP', 'mode': 'production', 'case': {},
                   'package_revision': manifest['package_revision'], 'artifact_hash': manifest['artifact_hash'],
                   'dictionary_systems': manifest['code_dictionary_systems'],
                   'dictionary_versions': manifest['code_dictionary_versions']}
        with patch('openchs_http._group_loaded', side_effect=AssertionError('must not execute')):
            with self.assertRaises(RequestError) as caught:
                service.handle(request)
        self.assertEqual(caught.exception.status, 409)


if __name__ == '__main__':
    unittest.main()
