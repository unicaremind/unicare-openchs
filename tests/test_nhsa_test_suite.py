import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from run_nhsa_test_suite import cleanup


class SuiteCleanupTests(unittest.TestCase):
    def setUp(self):
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.marker = {'test_only': True, 'deployment': str(self.output/'deployment')}
        (self.output/'suite-owner.json').write_text(json.dumps(self.marker))

    def test_cleanup_rejects_marker_for_another_deployment_without_docker(self):
        (self.output/'suite-owner.json').write_text(json.dumps(self.marker | {'deployment': '/other'}))
        with patch('run_nhsa_test_suite.docker') as docker:
            with self.assertRaises(ValueError):
                cleanup(self.output)
            docker.assert_not_called()

    def test_cleanup_rechecks_label_before_removing_container(self):
        with patch('run_nhsa_test_suite.docker', side_effect=[
            'some-container', json.dumps([{'Config': {'Labels': {'openchs.test_rehearsal': '/other'}}}])
        ]) as docker:
            with self.assertRaises(ValueError):
                cleanup(self.output)
            self.assertFalse(any(c.args[:2] == ('rm', '-f') for c in docker.call_args_list))

    def test_cleanup_is_idempotent_for_empty_owned_stack(self):
        with patch('run_nhsa_test_suite.docker', return_value='') as docker:
            cleanup(self.output)
            cleanup(self.output)
            self.assertFalse(any(c.args[:2] == ('rm', '-f') for c in docker.call_args_list))

    def test_cleanup_preserves_logs_and_removes_only_labelled_resources(self):
        inspected = json.dumps([{'Config': {'Labels': {
            'openchs.test_rehearsal': self.marker['deployment']}}}])
        with patch('run_nhsa_test_suite.docker', side_effect=[
            'owned-container', inspected, '', 'owned-network', '', '',
        ]) as docker, patch('run_nhsa_test_suite.subprocess.run',
                            return_value=SimpleNamespace(stdout=b'test log', stderr=b'')):
            cleanup(self.output)
            self.assertEqual((self.output/'container-logs/owned-container.log').read_bytes(), b'test log')
            docker.assert_any_call('rm', '-f', 'owned-container')
            docker.assert_any_call('network', 'rm', 'owned-network')


if __name__ == '__main__':
    unittest.main()
