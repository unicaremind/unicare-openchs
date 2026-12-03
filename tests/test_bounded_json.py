"""Pre-decode JSON resource checks with cumulative JSONL accounting."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from bounded_json import JSONBudget, MAX_JSON_DEPTH, bounded_json_lines, bounded_json_loads


class BoundedJSONTests(unittest.TestCase):
    def test_duplicate_keys_are_rejected_at_every_depth_after_unescaping(self):
        for text in ('{"ready":false,"ready":true}',
                     '{"nested":{"a":1,"\\u0061":2}}'):
            with self.subTest(text=text), self.assertRaisesRegex(
                    ValueError, 'duplicate object key: fixture.json'):
                bounded_json_loads(text, source='fixture.json')
        self.assertEqual(bounded_json_loads('[{"a":1},{"a":2}]'), [{'a': 1}, {'a': 2}])

    def test_nonfinite_constants_and_float_overflow_are_rejected(self):
        for token in ('NaN', 'Infinity', '-Infinity', '1e999', '-1e999'):
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, 'non-finite number'):
                bounded_json_loads('{"value":' + token + '}')
        self.assertEqual(bounded_json_loads('[1.25,-2e3,0]'), [1.25, -2000.0, 0])

    def test_jsonl_rejects_ambiguous_record_with_line_location(self):
        with self.assertRaisesRegex(ValueError, 'duplicate object key: rules.jsonl:3'):
            bounded_json_lines(b'{}\n\n{"id":1,"id":2}\n', source='rules.jsonl')

    def test_call_budget_can_tighten_but_not_raise_global_limit(self):
        with self.assertRaisesRegex(ValueError, 'tokens'):
            bounded_json_loads('[0,1]', budget=JSONBudget(max_tokens=2))
        with patch('bounded_json.MAX_JSON_TOKENS', 2):
            with self.assertRaisesRegex(ValueError, 'tokens'):
                bounded_json_loads('[0,1]', budget=JSONBudget(max_tokens=100))

    def test_depth_limit_is_inclusive_and_checked_before_decode(self):
        value = bounded_json_loads('['*MAX_JSON_DEPTH+'0'+']'*MAX_JSON_DEPTH)
        for _ in range(MAX_JSON_DEPTH):
            value = value[0]
        self.assertEqual(value, 0)
        with patch('bounded_json.json.loads', side_effect=AssertionError('must not decode')):
            with self.assertRaisesRegex(ValueError, 'JSON resource limit exceeded: depth'):
                bounded_json_loads('['*(MAX_JSON_DEPTH+1)+'0'+']'*(MAX_JSON_DEPTH+1))

    def test_tokens_count_keys_containers_and_values_but_not_string_contents(self):
        expected = {'a': [True, None, {}], 'quote': '[{\\\"}]\\'}
        text = json.dumps(expected)
        budget = JSONBudget()
        with patch('bounded_json.MAX_JSON_TOKENS', 8):
            self.assertEqual(bounded_json_loads(text, budget=budget), expected)
        self.assertEqual(budget.tokens, 8)
        with patch('bounded_json.MAX_JSON_TOKENS', 7), patch(
                'bounded_json.json.loads', side_effect=AssertionError('must not decode')):
            with self.assertRaisesRegex(ValueError, 'JSON resource limit exceeded: tokens'):
                bounded_json_loads(text)
        with patch('bounded_json.MAX_JSON_DEPTH', 1):
            text = json.dumps('[]{}'*3000)
            self.assertEqual(bounded_json_loads(text), '[]{}'*3000)

    def test_jsonl_shares_budget_and_does_not_split_unicode_string_separators(self):
        data = ('\n{"a":1}\n  \n' + json.dumps({'b': 'before\u2028after'}, ensure_ascii=False) + '\n[]\n').encode()
        expected = [{'a': 1}, {'b': 'before\u2028after'}, []]
        with patch('bounded_json.MAX_JSON_TOKENS', 7):
            self.assertEqual(bounded_json_lines(data), expected)
        with patch('bounded_json.MAX_JSON_TOKENS', 6), patch('bounded_json.json.loads', wraps=json.loads) as decoder:
            with self.assertRaisesRegex(ValueError, 'tokens: rules.jsonl:5'):
                bounded_json_lines(data, source='rules.jsonl')
            self.assertEqual(decoder.call_count, 2)

    def test_separate_documents_can_share_a_budget(self):
        budget = JSONBudget()
        with patch('bounded_json.MAX_JSON_TOKENS', 2):
            self.assertEqual(bounded_json_loads('[]', budget=budget), [])
            self.assertEqual(bounded_json_loads('{}', budget=budget), {})
            with self.assertRaisesRegex(ValueError, 'tokens: third.json'):
                bounded_json_loads('null', source='third.json', budget=budget)
        self.assertEqual(bounded_json_loads('null'), None)

    def test_standard_decoder_still_rejects_invalid_grammar(self):
        for text in ('{"a":}', '{]', '"unterminated', '[1,,2]', 'true false'):
            with self.subTest(text=text), self.assertRaises(json.JSONDecodeError):
                bounded_json_loads(text)


if __name__ == '__main__':
    unittest.main()
