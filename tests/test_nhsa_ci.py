import copy
import unittest

from run_nhsa_ci import require_acceptance, require_unit_success


class CIEvidenceTests(unittest.TestCase):
    def test_skipped_empty_or_failed_regressions_cannot_pass_ci(self):
        result = dict(status='passed', tests_run=43, failures=0, errors=0, skipped=0)
        require_unit_success(result)
        for change in ({'tests_run': 0}, {'tests_run': True}, {'skipped': 1},
                       {'errors': 1}, {'failures': 1}, {'status': 'failed'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                require_unit_success(result | change)

    def acceptance(self):
        return dict(status='passed', cleanup='passed', test_only=True, production_ready=False,
            scenarios=[dict(scenario=name, status='passed', audit_rows=1,
                activity_attempts=[1] if name == 'baseline' else [1, 2],
                test_source_authenticated=True, test_source_inventory_verified=True,
                automatic_source_producer=True, retry_uuid_stable=True)
                for name in ('baseline', 'rollback', 'timeout', 'crash')])

    def test_cleanup_failure_or_missing_scenario_cannot_pass_ci(self):
        result = self.acceptance()
        require_acceptance(result)
        for change in ({'cleanup': 'failed'}, {'production_ready': True},
                       {'scenarios': result['scenarios'][:3]},
                       {'scenarios': [result['scenarios'][0]] * 4}):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                require_acceptance(result | change)

    def test_regressed_retry_auth_or_audit_cannot_pass_ci(self):
        for field, value in (('audit_rows', 0), ('activity_attempts', [1]),
                             ('retry_uuid_stable', False), ('test_source_authenticated', False),
                             ('test_source_inventory_verified', False), ('automatic_source_producer', False)):
            result = copy.deepcopy(self.acceptance())
            result['scenarios'][-1][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                require_acceptance(result)


if __name__ == '__main__':
    unittest.main()
