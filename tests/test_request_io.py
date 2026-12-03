"""Resource bounds for request files and already decoded Python inputs."""
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from request_io import check_request_object, read_request_json


class RequestInputTests(unittest.TestCase):
    def test_request_files_reject_ambiguous_keys_and_nonfinite_numbers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'input.json'
            for source in ('case', 'context'):
                for payload, reason in [(b'{"region":"a","region":"b"}', 'duplicate object key'),
                                        (b'{"age":1e999}', 'non-finite number')]:
                    with self.subTest(source=source, payload=payload):
                        path.write_bytes(payload)
                        with self.assertRaisesRegex(ValueError, reason + ': ' + source):
                            read_request_json(path, source=source)

    def test_object_limits_are_inclusive(self):
        value = {'a': [None, True, '中']}
        for name, limit, reason in [('MAX_REQUEST_DEPTH', 2, 'depth'),
                                    ('MAX_REQUEST_TOKENS', 6, 'tokens'),
                                    ('MAX_REQUEST_STRING_BYTES', 4, 'string bytes')]:
            with self.subTest(name=name):
                with patch('request_io.'+name, limit):
                    check_request_object(value, source='case')
                with patch('request_io.'+name, limit-1):
                    with self.assertRaisesRegex(ValueError, 'resource limit exceeded: '+reason):
                        check_request_object(value, source='case')

    def test_cycles_rejected_but_shared_acyclic_values_are_allowed(self):
        shared = ['x']
        with patch('request_io.MAX_REQUEST_TOKENS', 5), patch('request_io.MAX_REQUEST_STRING_BYTES', 2):
            check_request_object([shared, shared], source='case')
        with patch('request_io.MAX_REQUEST_STRING_BYTES', 1):
            with self.assertRaisesRegex(ValueError, 'string bytes'):
                check_request_object([shared, shared], source='case')
        cycle = []; cycle.append(cycle)
        with self.assertRaisesRegex(ValueError, 'contains a cycle'):
            check_request_object(cycle, source='case')

    def test_non_json_values_and_nonfinite_numbers_are_rejected(self):
        for value in ({1: 'not a JSON key'}, {1, 2}, b'bytes', (1,), math.inf, -math.inf, math.nan):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'invalid request JSON'):
                check_request_object(value, source='case')

    def test_case_and_context_files_have_independent_byte_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'input.json'
            path.write_bytes(b'{}')
            for source, name in [('case', 'MAX_CASE_FILE_BYTES'), ('context', 'MAX_CONTEXT_FILE_BYTES')]:
                with self.subTest(source=source):
                    with patch('request_io.'+name, 2):
                        self.assertEqual(read_request_json(path, source=source), {})
                    with patch('request_io.'+name, 1), patch(
                            'request_io.bounded_json_loads', side_effect=AssertionError('must not decode')):
                        with self.assertRaisesRegex(ValueError, 'file bytes: '+source):
                            read_request_json(path, source=source)

    def test_request_file_uses_small_json_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'input.json'
            path.write_bytes(b'[null,true]')
            with patch('request_io.MAX_REQUEST_TOKENS', 3):
                self.assertEqual(read_request_json(path, source='case'), [None, True])
            with patch('request_io.MAX_REQUEST_TOKENS', 2):
                with self.assertRaisesRegex(ValueError, 'JSON resource limit exceeded: tokens: case'):
                    read_request_json(path, source='case')


if __name__ == '__main__':
    unittest.main()
