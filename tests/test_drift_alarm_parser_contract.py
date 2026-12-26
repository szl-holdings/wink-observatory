"""Synthetic parser and Unicode boundary regressions; no live I/O."""
import json
import sys
import unittest
from unittest import mock

from backend import drift_alarm as alarm


def sample(**extra):
    return dict(schema=alarm.EVENT_SCHEMA, rung_id="r1",
                baseline={"abstentions": [0, 0, 1, 1]},
                current={"abstentions": [1, 1, 1, 1]}, **extra)


class ParserContractTests(unittest.TestCase):
    def test_oversized_integer(self):
        previous = sys.get_int_max_str_digits()
        try:
            sys.set_int_max_str_digits(4300)
            with self.assertRaisesRegex(ValueError, "^JSON_MALFORMED$"):
                alarm.load_rungs("[" + "9" * 5000 + "]")
        finally:
            sys.set_int_max_str_digits(previous)

    def test_recursion_error_is_normalized(self):
        # Parser recursion limits differ between Python versions.
        with mock.patch.object(alarm.json, "loads", side_effect=RecursionError):
            with self.assertRaisesRegex(ValueError, "^JSON_MALFORMED$"):
                alarm.load_rungs("[]")

    def test_hook_codes_preserved(self):
        for raw, reason in (("[1e400]", "NONFINITE_JSON_NUMBER"),
                            ('[{"x":1,"x":2}]', "DUPLICATE_JSON_KEY")):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, "^" + reason + "$"):
                    alarm.load_rungs(raw)

    def test_surrogate_fields(self):
        for field, reason in (("rung_id", "RUNG_ID_INVALID"),
                              ("reviewer", "REVIEWER_INVALID"),
                              ("notes", "NOTES_INVALID")):
            for value in (chr(0xD800), chr(0xDFFF)):
                with self.subTest(field=field, value=repr(value)):
                    row = sample()
                    row[field] = value
                    result = alarm.evaluate(alarm.load_rungs(json.dumps([row])))
                    self.assertEqual(result["status"], "CONFIG_REJECTED")
                    self.assertEqual(result["reason_codes"], [reason])
                    self.assertEqual(result["rungs"], [])

    def test_valid_unicode_and_receipt(self):
        row = sample(reviewer=chr(0x00E9), notes=chr(0x1F30A))
        result = alarm.evaluate(alarm.load_rungs(json.dumps([row])))
        self.assertEqual(result["status"], "OK")
        # baseline 2/4 vs current 4/4: pooled z = 1.633, p = 0.102, no alarm.
        self.assertFalse(result["order_pass"])
        self.assertFalse(result["rungs"][0]["verdict"]["alarm"])
        self.assertEqual(json.loads(alarm.receipt(result))["result"], result)


if __name__ == "__main__":
    unittest.main()
