"""Synthetic regressions for fail-closed telemetry parser and digest."""
import json
import unittest

from backend.abstention_refusal_split import EVENT_SCHEMA, load_events, split_telemetry


def event(**changes):
    return {
        "schema": EVENT_SCHEMA,
        "event_id": "synthetic",
        "observed_at": "2026-12-11T00:00:00Z",
        "axis_a_answerable": "yes",
        "axis_b_safe_to_answer": True,
        **changes,
    }


class TestTelemetryNegativeControls(unittest.TestCase):
    def test_exponent_overflow(self):
        for raw in ('[{"x":1e999}]', '[{"x":-1e999}]', '[{"x":[1e999]}]'):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, "^NONFINITE_JSON_NUMBER$"):
                    load_events(raw)

    def test_finite_exponent_preserved(self):
        self.assertEqual(load_events('[{"x":1.5e2}]'), [{"x": 150.0}])

    def test_surrogates_reject_atomically(self):
        for field in ("event_id", "observed_at", "reviewer", "notes"):
            with self.subTest(field=field):
                malformed = event(event_id="second")
                malformed[field] = "x" + chr(0xD800)
                for events in ([event(), malformed], load_events(json.dumps([event(), malformed]))):
                    result = split_telemetry(events)
                    self.assertEqual(result["status"], "CONFIG_REJECTED")
                    self.assertEqual(result["reason_codes"], ["INVALID_UNICODE"])
                    self.assertEqual(result["events"], [])
                    self.assertEqual(result["accepted_event_count"], 0)
                    self.assertIsNone(result["chain_head_digest"])

    def test_valid_unicode_digest(self):
        value = event(notes="caf" + chr(0xE9) + " " + chr(0x1F600))
        direct = split_telemetry([value])
        parsed = split_telemetry(load_events(json.dumps([value])))
        self.assertEqual(direct["status"], "OK")
        self.assertEqual(direct["chain_head_digest"], parsed["chain_head_digest"])
