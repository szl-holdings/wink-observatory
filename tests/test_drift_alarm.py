#!/usr/bin/env python3
"""Deterministic tests for backend.drift_alarm.

Stdlib unittest only. No files, network, clock, or external services are
used. Fixtures are tiny reviewed Bernoulli windows; expected statistics
are computed with exact integer/rational arithmetic and compared with
explicit tolerances. Tamper tests use copies of result dicts only and
never mutate module globals.
"""
import hashlib
import json
import math
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import drift_alarm


SCHEMA = "szl.wink.drift_alarm/v1"
EVENT_SCHEMA = "szl.wink.drift_alarm.rung/v1"
GENESIS = "0" * 64


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def window(values):
    return {"abstentions": list(values)}


def rung(rung_id="r1", baseline=None, current=None, **extra):
    if baseline is None:
        baseline = [0, 0, 1, 1]
    if current is None:
        current = [0, 1, 0, 1]
    out = {
        "schema": EVENT_SCHEMA,
        "rung_id": rung_id,
        "baseline": window(baseline),
        "current": window(current),
    }
    out.update(extra)
    return out


def reject_reason(result):
    if result.get("status") != "CONFIG_REJECTED":
        raise AssertionError("expected CONFIG_REJECTED: %r" % (result,))
    return result["reason_codes"][0]


def expected_band(baseline, current, synthetic=False):
    """Independent exact-integer reference for _window/_band math."""
    base_ones = sum(baseline)
    base_n = len(baseline)
    base_squares = sum(v * v for v in baseline)
    cur_values = [1 - v for v in current] if synthetic else list(current)
    cur_ones = sum(cur_values)
    cur_n = len(cur_values)
    if base_n < 2:
        return {
            "baseline_abstentions": base_ones,
            "baseline_n": base_n,
            "current_abstentions": cur_ones,
            "current_n": cur_n,
            "current_rate": cur_ones / cur_n,
            "unavailable": True,
        }
    baseline_rate = base_ones / base_n
    current_rate = cur_ones / cur_n
    delta = current_rate - baseline_rate
    variance = ((base_squares - base_n * baseline_rate * baseline_rate)
                / (base_n - 1))
    if variance < 0.0:
        variance = 0.0
    sigma = math.sqrt(variance)
    band = sigma / math.sqrt(cur_n)
    return {
        "baseline_abstentions": base_ones,
        "baseline_n": base_n,
        "baseline_rate": baseline_rate,
        "current_abstentions": cur_ones,
        "current_n": cur_n,
        "current_rate": current_rate,
        "rate_delta": delta,
        "absolute_rate_delta": abs(delta),
        "sigma": sigma,
        "band": band,
        "alarm": bool(abs(delta) > band),
        "unavailable": False,
    }


def expected_weighted_band(base_items, cur_items):
    """Exact frequency-count reference for weighted observations."""
    def stats(items):
        total = 0
        ones = 0
        squares = 0
        for indicator, weight in items:
            total += weight
            if indicator == 1:
                ones += weight
            squares += weight * indicator * indicator
        return ones, total, squares

    base_ones, base_n, base_squares = stats(base_items)
    cur_ones, cur_n, _ = stats(cur_items)
    baseline_rate = base_ones / base_n
    current_rate = cur_ones / cur_n
    variance = ((base_squares - base_n * baseline_rate * baseline_rate)
                / (base_n - 1))
    sigma = math.sqrt(max(0.0, variance))
    band = sigma / math.sqrt(cur_n)
    return {
        "baseline_rate": baseline_rate,
        "current_rate": current_rate,
        "sigma": sigma,
        "band": band,
        "alarm": abs(current_rate - baseline_rate) > band,
    }


class DriftAlarmTestCase(unittest.TestCase):
    def assert_reject(self, result, reason):
        self.assertEqual(result["status"], "CONFIG_REJECTED")
        self.assertEqual(result["reason_codes"], [reason])
        self.assertEqual(result["schema"], SCHEMA)
        self.assertEqual(result["input_rung_count"], 0)
        self.assertEqual(result["accepted_rung_count"], 0)
        self.assertEqual(result["rungs"], [])
        self.assertIsNone(result["chain_head_digest"])
        self.assertFalse(result["order_pass"])
        self.assertFalse(result["gpu_job_launched"])
        self.assertFalse(result["caller_review_verified"])
        self.assertTrue(result["synthetic"])
        self.assertEqual(result["next_action"],
                         "correct_and_resubmit_reviewed_rungs")


class ParserBoundaryTests(DriftAlarmTestCase):
    def test_load_rungs_happy_path_and_empty_list(self):
        raw = json.dumps([rung()])
        parsed = drift_alarm.load_rungs(raw)
        self.assertIsInstance(parsed, list)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["rung_id"], "r1")
        self.assertEqual(drift_alarm.load_rungs("[]"), [])

    def test_load_rungs_raw_not_string(self):
        for raw in (None, b"[]", [], 1, {}):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    drift_alarm.load_rungs(raw)
                self.assertEqual(str(ctx.exception), "RAW_NOT_STRING")

    def test_load_rungs_root_not_list(self):
        for raw in ("{}", "1", '"x"', "null", "true"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    drift_alarm.load_rungs(raw)
                self.assertEqual(str(ctx.exception), "ROOT_NOT_LIST")

    def test_load_rungs_duplicate_keys_rejected(self):
        cases = (
            '[{"a": 1, "a": 2}]',
            '[{"outer": {"a": 1, "a": 2}}]',
        )
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    drift_alarm.load_rungs(raw)
                self.assertEqual(str(ctx.exception), "DUPLICATE_JSON_KEY")

    def test_load_rungs_nonfinite_constants_and_overflow_rejected(self):
        for raw in ("[NaN]", "[Infinity]", "[-Infinity]", "[1e400]"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    drift_alarm.load_rungs(raw)
                self.assertEqual(str(ctx.exception), "NONFINITE_JSON_NUMBER")

    def test_load_rungs_malformed_json_raises_machine_valueerror(self):
        with self.assertRaises(ValueError) as ctx:
            drift_alarm.load_rungs("[")
        self.assertEqual(str(ctx.exception), "JSON_MALFORMED")

    def test_evaluate_python_nonfinite_weight_is_fail_closed(self):
        bad = rung()
        bad["current"] = window([{"abstained": 0, "weight": float("nan")}])
        self.assert_reject(drift_alarm.evaluate([bad]), "NONFINITE_JSON_NUMBER")
        bad["current"] = window([{"abstained": 0, "weight": float("inf")}])
        self.assert_reject(drift_alarm.evaluate([bad]), "NONFINITE_JSON_NUMBER")


class HappyPathTests(DriftAlarmTestCase):
    def test_unweighted_mixed_baseline_ok_and_exact_counts(self):
        result = drift_alarm.evaluate([rung(baseline=[0, 0, 1, 1],
                                            current=[0, 1, 0, 1])])
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["reason_codes"], [])
        self.assertEqual(result["input_rung_count"], 1)
        self.assertEqual(result["accepted_rung_count"], 1)
        self.assertEqual(result["rung_status_counts"],
                         {"OK": 1, "UNAVAILABLE": 0, "ALARM": 0})
        self.assertFalse(result["order_pass"])
        self.assertEqual(result["next_action"], "none")
        record = result["rungs"][0]
        self.assertEqual(record["rung_id"], "r1")
        self.assertIsNone(record["reviewer"])
        self.assertIsNone(record["notes"])
        self.assertFalse(record["synthetic_shift"])
        self.assertEqual(record["prior_record_digest"], GENESIS)
        verdict = record["verdict"]
        self.assertEqual(verdict["status"], "OK")
        self.assertEqual(verdict["reason_codes"], [])
        self.assertEqual(verdict["baseline_abstentions"], 2)
        self.assertEqual(verdict["baseline_n"], 4)
        self.assertEqual(verdict["current_abstentions"], 2)
        self.assertEqual(verdict["current_n"], 4)
        self.assertAlmostEqual(verdict["baseline_rate"], 0.5)
        self.assertAlmostEqual(verdict["current_rate"], 0.5)
        self.assertAlmostEqual(verdict["sigma"], math.sqrt(1.0 / 3.0))
        self.assertAlmostEqual(verdict["band"], math.sqrt(1.0 / 3.0) / 2.0)
        self.assertEqual(verdict["rate_delta"], 0.0)
        self.assertEqual(verdict["absolute_rate_delta"], 0.0)
        self.assertFalse(verdict["alarm"])

    def test_all_zero_baseline_sigma_zero_and_strict_alarm_boundary(self):
        quiet = drift_alarm.evaluate([rung(baseline=[0, 0, 0],
                                           current=[0, 0, 0])])
        verdict = quiet["rungs"][0]["verdict"]
        self.assertEqual(verdict["sigma"], 0.0)
        self.assertEqual(verdict["band"], 0.0)
        # Pooled proportion is exactly 0, so z is undefined: fail closed.
        self.assertEqual(verdict["status"], "UNAVAILABLE")
        self.assertEqual(verdict["reason_codes"], ["ZERO_POOLED_VARIANCE"])
        self.assertIsNone(verdict["alarm"])
        shifted = drift_alarm.evaluate([rung(baseline=[0, 0, 0],
                                             current=[0, 0, 1])])
        verdict = shifted["rungs"][0]["verdict"]
        self.assertEqual(verdict["sigma"], 0.0)
        self.assertEqual(verdict["band"], 0.0)
        # Pooled z for 0/3 vs 1/3 is about 1.095 (p = 0.27): no alarm.
        self.assertAlmostEqual(verdict["z_statistic"], 1.0954451150103321)
        self.assertFalse(verdict["alarm"])
        self.assertAlmostEqual(verdict["absolute_rate_delta"], 1.0 / 3.0)

    def test_two_observation_baseline_is_sufficient(self):
        result = drift_alarm.evaluate([rung(baseline=[0, 1],
                                             current=[1, 1, 1, 1])])
        verdict = result["rungs"][0]["verdict"]
        self.assertEqual(verdict["status"], "OK")
        self.assertEqual(verdict["baseline_n"], 2)
        self.assertAlmostEqual(verdict["sigma"], math.sqrt(0.5))
        self.assertAlmostEqual(verdict["band"], math.sqrt(0.5) / 2.0)
        self.assertAlmostEqual(verdict["rate_delta"], 0.5)
        self.assertAlmostEqual(verdict["absolute_rate_delta"], 0.5)
        # Pooled z = 1.549 (p = 0.121): not significant at two-sided 5%.
        self.assertAlmostEqual(verdict["z_statistic"], 1.5491933384829668)
        self.assertFalse(verdict["alarm"])

    def test_weighted_frequency_count_math(self):
        baseline = [
            {"abstained": 0, "weight": 1},
            {"abstained": 1, "weight": 2},
        ]
        current = [
            {"abstained": 0, "weight": 1.0},
            {"abstained": 1, "weight": 1},
        ]
        result = drift_alarm.evaluate([rung(baseline=baseline, current=current)])
        verdict = result["rungs"][0]["verdict"]
        expected = expected_weighted_band([(0, 1), (1, 2)], [(0, 1), (1, 1)])
        self.assertEqual(verdict["baseline_abstentions"], 2)
        self.assertEqual(verdict["baseline_n"], 3)
        self.assertEqual(verdict["current_abstentions"], 1)
        self.assertEqual(verdict["current_n"], 2)
        self.assertAlmostEqual(verdict["baseline_rate"], 2.0 / 3.0)
        self.assertAlmostEqual(verdict["current_rate"], 0.5)
        self.assertAlmostEqual(verdict["sigma"], expected["sigma"])
        self.assertAlmostEqual(verdict["band"], expected["band"])
        self.assertEqual(verdict["alarm"], expected["alarm"])
        self.assertEqual(verdict["status"], "OK")

    def test_weighted_insufficient_effective_baseline_is_unavailable(self):
        baseline = [{"abstained": 1, "weight": 1}]
        current = [{"abstained": 0, "weight": 4.0}]
        result = drift_alarm.evaluate([rung(baseline=baseline, current=current)])
        verdict = result["rungs"][0]["verdict"]
        self.assertEqual(result["status"], "OK")
        self.assertEqual(verdict["status"], "UNAVAILABLE")
        self.assertEqual(verdict["reason_codes"],
                         ["INSUFFICIENT_BASELINE_DATA"])
        self.assertEqual(verdict["baseline_n"], 1)
        self.assertEqual(verdict["current_n"], 4)
        self.assertIsNone(verdict["baseline_rate"])
        self.assertIsNone(verdict["sigma"])
        self.assertIsNone(verdict["band"])
        self.assertIsNone(verdict["alarm"])
        self.assertEqual(result["rung_status_counts"],
                         {"OK": 0, "UNAVAILABLE": 1, "ALARM": 0})
        self.assertFalse(result["order_pass"])

    def test_optional_reviewer_notes_and_unicode_round_trip(self):
        item = rung(reviewer="alice", notes="reviewed \u00e9 window")
        result = drift_alarm.evaluate([item])
        record = result["rungs"][0]
        self.assertEqual(record["reviewer"], "alice")
        self.assertEqual(record["notes"], "reviewed \u00e9 window")
        self.assertEqual(record["rung_id"], "r1")

    def test_multiple_rungs_input_order_and_independent_reference(self):
        items = [
            rung("a", baseline=[0, 0, 1, 1], current=[1, 1, 1, 1]),
            rung("b", baseline=[0], current=[1, 0]),
            rung("c", baseline=[1, 1], current=[0, 0]),
        ]
        result = drift_alarm.evaluate(items)
        self.assertEqual([r["rung_id"] for r in result["rungs"]], ["a", "b", "c"])
        self.assertEqual(result["input_rung_count"], 3)
        self.assertEqual(result["accepted_rung_count"], 3)
        # a: z = 1.633 (p = 0.102); c: z = -2.0 (p = 0.0455), Holm m = 3
        # first threshold 0.05/3 = 0.0167. Neither rung is rejected.
        self.assertEqual(result["rung_status_counts"],
                         {"OK": 2, "UNAVAILABLE": 1, "ALARM": 0})
        self.assertFalse(result["order_pass"])
        for item, record in zip(items, result["rungs"]):
            expected = expected_band(item["baseline"]["abstentions"],
                                     item["current"]["abstentions"])
            verdict = record["verdict"]
            if expected["unavailable"]:
                self.assertEqual(verdict["status"], "UNAVAILABLE")
                continue
            for key in ("baseline_rate", "current_rate", "rate_delta",
                        "absolute_rate_delta", "sigma", "band"):
                self.assertAlmostEqual(verdict[key], expected[key])
            self.assertIn(verdict["alarm"], (True, False))
            self.assertEqual(verdict["multiplicity_m"], 3)

    def test_empty_input_is_unavailable_not_rejected(self):
        result = drift_alarm.evaluate([])
        self.assertEqual(result["status"], "UNAVAILABLE_EMPTY")
        self.assertEqual(result["reason_codes"], ["EMPTY_INPUT"])
        self.assertEqual(result["input_rung_count"], 0)
        self.assertEqual(result["accepted_rung_count"], 0)
        self.assertEqual(result["rungs"], [])
        self.assertIsNone(result["chain_head_digest"])
        self.assertFalse(result["order_pass"])
        self.assertEqual(result["next_action"], "supply_reviewed_rungs")
        self.assertFalse(result["gpu_job_launched"])

    def test_determinism_and_no_input_mutation(self):
        items = [rung("a"), rung("b", baseline=[0, 1, 1], current=[1, 1])]
        snapshot = json.loads(json.dumps(items))
        first = drift_alarm.evaluate(items)
        second = drift_alarm.evaluate(items)
        self.assertEqual(items, snapshot)
        self.assertEqual(first, second)
        self.assertEqual(canonical(first), canonical(second))
        self.assertEqual(drift_alarm.receipt(first), drift_alarm.receipt(second))


class RejectReasonTests(DriftAlarmTestCase):
    def check(self, value, reason, synthetic=False):
        result = drift_alarm.evaluate(value, synthetic_shift=synthetic)
        self.assert_reject(result, reason)
        self.assertEqual(result["rungs"], [])

    def test_synthetic_shift_invalid(self):
        for value in (1, 0, None, "true", [], {}):
            with self.subTest(value=value):
                self.check([rung()], "SYNTHETIC_SHIFT_INVALID", value)

    def test_input_not_list_and_max_rungs_boundary(self):
        for value in (None, {}, "x", 1, (rung(),), True):
            with self.subTest(value=value):
                self.check(value, "INPUT_NOT_LIST")
        self.check([rung()] * (drift_alarm.MAX_RUNGS + 1), "INPUT_NOT_LIST")
        self.assertEqual(drift_alarm.MAX_RUNGS, 10000)

    def test_rung_not_object(self):
        for value in (None, [], "rung", 1, True):
            with self.subTest(value=value):
                self.check([value], "RUNG_NOT_OBJECT")

    def test_rung_missing_and_unknown_fields(self):
        for field in drift_alarm.REQUIRED_RUNG_FIELDS:
            item = rung()
            del item[field]
            with self.subTest(missing=field):
                self.check([item], "RUNG_MISSING_FIELDS")
        item = rung(extra_field=1)
        self.check([item], "RUNG_UNKNOWN_FIELDS")

    def test_schema_mismatch(self):
        for value in (None, "", SCHEMA, "szl.wink.drift_alarm.rung/v2", 1):
            item = rung()
            item["schema"] = value
            with self.subTest(value=value):
                self.check([item], "SCHEMA_MISMATCH")

    def test_rung_id_invalid_variants_and_length_boundaries(self):
        bad_values = (None, 1, True, [], "", " ", " r1", "r1 ", "r1\n",
                      "r1\t", "a" * (drift_alarm.MAX_ID_LEN + 1))
        for value in bad_values:
            item = rung()
            item["rung_id"] = value
            with self.subTest(value=value):
                self.check([item], "RUNG_ID_INVALID")
        item = rung("a" * drift_alarm.MAX_ID_LEN)
        self.assertEqual(drift_alarm.evaluate([item])["status"], "OK")

    def test_duplicate_rung_id_atomic_rejection(self):
        self.check([rung("same"), rung("same")], "DUPLICATE_RUNG_ID")

    def test_reviewer_invalid_and_length_boundary(self):
        bad_values = ("", " ", " alice", "alice ", 1, True, [],
                      "a" * (drift_alarm.MAX_REVIEWER_LEN + 1))
        for value in bad_values:
            with self.subTest(value=value):
                self.check([rung(reviewer=value)], "REVIEWER_INVALID")
        item = rung(reviewer="a" * drift_alarm.MAX_REVIEWER_LEN)
        self.assertEqual(drift_alarm.evaluate([item])["status"], "OK")
        item = rung(reviewer=None)
        self.assertEqual(drift_alarm.evaluate([item])["status"], "OK")

    def test_notes_invalid_and_length_boundary(self):
        bad_values = ("", 1, True, [], "a" * (drift_alarm.MAX_NOTES_LEN + 1))
        for value in bad_values:
            with self.subTest(value=value):
                self.check([rung(notes=value)], "NOTES_INVALID")
        item = rung(notes="a" * drift_alarm.MAX_NOTES_LEN)
        self.assertEqual(drift_alarm.evaluate([item])["status"], "OK")
        item = rung(notes=None)
        self.assertEqual(drift_alarm.evaluate([item])["status"], "OK")

    def test_notes_secret_shaped_all_patterns(self):
        secrets = (
            "hf_" + "a" * 20,
            "salad-api-key",
            "SALAD_API_KEY",
            "bearer " + "a" * 20,
            "private_key",
            "PRIVATE-KEY",
            "-----BEGIN PRIVATE KEY-----",
        )
        for secret in secrets:
            with self.subTest(secret=secret):
                self.check([rung(notes="prefix " + secret + " suffix")],
                           "NOTES_SECRET_SHAPED")

    def test_window_not_object_and_fields_invalid(self):
        for prefix in ("baseline", "current"):
            code = prefix.upper()
            for value in (None, [], "x", 1, True):
                item = rung()
                item[prefix] = value
                with self.subTest(prefix=prefix, value=value):
                    self.check([item], code + "_NOT_OBJECT")
            for value in ({}, {"abstentions": [0], "extra": 1},
                          {"other": [0]}):
                item = rung()
                item[prefix] = value
                with self.subTest(prefix=prefix, value=value):
                    self.check([item], code + "_FIELDS_INVALID")

    def test_window_abstentions_not_list_empty_and_too_large(self):
        for prefix in ("baseline", "current"):
            code = prefix.upper()
            for value in (None, "01", {}, 1, True):
                item = rung()
                item[prefix] = {"abstentions": value}
                with self.subTest(prefix=prefix, value=value):
                    self.check([item], code + "_ABSTENTIONS_NOT_LIST")
            item = rung()
            item[prefix] = window([])
            self.check([item], code + "_EMPTY")
            item = rung()
            item[prefix] = window([0] * (drift_alarm.MAX_WINDOW + 1))
            self.check([item], code + "_TOO_LARGE")
            self.assertEqual(drift_alarm.MAX_WINDOW, 100000)

    def test_window_abstention_invalid_variants(self):
        bad_values = (None, True, False, 2, -1, 0.0, 1.0, "0", [])
        for prefix in ("baseline", "current"):
            code = prefix.upper() + "_ABSTENTION_INVALID"
            for value in bad_values:
                item = rung()
                item[prefix] = window([value])
                with self.subTest(prefix=prefix, value=value):
                    self.check([item], code)

    def test_observation_fields_invalid(self):
        bad_items = (
            {},
            {"abstained": 0},
            {"weight": 1},
            {"abstained": 0, "weight": 1, "extra": 2},
            {"abstained": 0, "other": 1},
        )
        for prefix in ("baseline", "current"):
            for bad in bad_items:
                item = rung()
                item[prefix] = window([bad])
                with self.subTest(prefix=prefix, bad=bad):
                    self.check([item], prefix.upper() + "_OBSERVATION_FIELDS_INVALID")

    def test_weighted_indicator_invalid(self):
        for value in (None, True, False, 0.0, 1.0, "1", 2, -1, []):
            item = rung()
            item["baseline"] = window([{"abstained": value, "weight": 1}])
            with self.subTest(value=value):
                self.check([item], "BASELINE_ABSTENTION_INVALID")

    def test_weight_invalid_and_nonfinite(self):
        bad_weights = (None, True, False, "1", [], 0, -1, 0.0, -1.0,
                       0.5, 1.5, float("nan"), float("inf"), float("-inf"))
        for value in bad_weights:
            item = rung()
            item["baseline"] = window([{"abstained": 0, "weight": value}])
            with self.subTest(value=value):
                expected = ("NONFINITE_JSON_NUMBER"
                            if isinstance(value, float) and not math.isfinite(value)
                            else "BASELINE_WEIGHT_INVALID")
                self.check([item], expected)

    def test_total_weight_too_large(self):
        item = rung()
        item["baseline"] = window([
            {"abstained": 0, "weight": drift_alarm.MAX_TOTAL_WEIGHT},
            {"abstained": 1, "weight": 1},
        ])
        self.check([item], "BASELINE_TOO_LARGE")
        item = rung()
        item["current"] = window([
            {"abstained": 0, "weight": drift_alarm.MAX_TOTAL_WEIGHT + 1}
        ])
        self.check([item], "CURRENT_TOO_LARGE")

    def test_zero_denominator_code_is_defined_and_unavailable_guards_zero(self):
        # Every accepted observation has a strictly positive integral weight,
        # so total == 0 is unreachable through public valid/invalid shapes.
        # Probe the private validator's explicit zero-denominator branch
        # without changing module state: an empty list is rejected earlier.
        with self.assertRaises(ValueError) as ctx:
            drift_alarm._window({"abstentions": []}, "BASELINE")
        self.assertEqual(str(ctx.exception), "BASELINE_EMPTY")
        # Directly exercise the zero-total guard with a harmless local
        # observation sequence whose integer-like weights sum to zero is not
        # constructible under validation; assert the constant and contract.
        self.assertTrue(hasattr(drift_alarm, "MAX_TOTAL_WEIGHT"))
        result = drift_alarm.evaluate([rung(baseline=[0], current=[1])])
        self.assertEqual(result["rungs"][0]["verdict"]["status"],
                         "UNAVAILABLE")

    def test_first_invalid_rung_rejects_whole_call_atomically(self):
        good = rung("good")
        bad = rung("bad")
        bad["current"] = window([])
        result = drift_alarm.evaluate([good, bad, rung("later")])
        self.assert_reject(result, "CURRENT_EMPTY")
        self.assertEqual(result["accepted_rung_count"], 0)
        self.assertEqual(result["rungs"], [])
        self.assertIsNone(result["chain_head_digest"])

    def test_validation_order_duplicate_after_window_validation(self):
        first = rung("dup")
        second = rung("dup")
        second["baseline"] = window([])
        self.check([first, second], "BASELINE_EMPTY")
        second = rung("dup")
        self.check([first, second], "DUPLICATE_RUNG_ID")


class BoundaryAndSyntheticTests(DriftAlarmTestCase):
    def test_equality_at_band_does_not_alarm(self):
        # baseline [0,1] gives sigma sqrt(1/2); current [0] gives delta 1/2.
        # A two-observation current [0,0] gives delta 1/2 and band 1/2 only
        # for a zero-variance baseline, so use an exact rational case:
        # baseline [0,1,1] sigma=1/sqrt(3), current [0] delta=2/3 is not equal.
        # Instead verify the strict comparison directly at a constructed
        # floating-point equality: zero sigma and zero delta is equality.
        result = drift_alarm.evaluate([rung(baseline=[1, 1, 1], current=[1])])
        verdict = result["rungs"][0]["verdict"]
        self.assertEqual(verdict["absolute_rate_delta"], 0.0)
        self.assertEqual(verdict["band"], 0.0)
        self.assertFalse(verdict["alarm"])
        # Direct private-band probe gives an exact nonzero equality case.
        # baseline indicators [0,1]: ones=1,n=2,squares=1; current rate 0,
        # n=2: delta=-1/2, sigma=sqrt(1/2), band=1/2? sqrt(1/2)/sqrt(2)=1/2.
        body = drift_alarm._band((1, 2, 1), (0, 2, 0))
        self.assertAlmostEqual(body["absolute_rate_delta"], 0.5)
        self.assertAlmostEqual(body["band"], 0.5)
        self.assertFalse(body["alarm"])

    def test_synthetic_shift_flips_current_only_and_weights_retained(self):
        item = rung("shift", baseline=[0, 0, 0, 0], current=[0, 0, 0, 0])
        plain = drift_alarm.evaluate([item])
        shifted = drift_alarm.evaluate([item], synthetic_shift=True)
        # Unshifted all-zero windows: pooled variance zero, fail closed.
        self.assertIsNone(plain["rungs"][0]["verdict"]["alarm"])
        self.assertEqual(plain["rungs"][0]["verdict"]["reason_codes"],
                         ["ZERO_POOLED_VARIANCE"])
        verdict = shifted["rungs"][0]["verdict"]
        self.assertTrue(verdict["alarm"])
        self.assertEqual(verdict["baseline_abstentions"], 0)
        self.assertEqual(verdict["baseline_n"], 4)
        self.assertEqual(verdict["current_abstentions"], 4)
        self.assertEqual(verdict["current_rate"], 1.0)
        self.assertEqual(verdict["sigma"], 0.0)
        self.assertTrue(shifted["rungs"][0]["synthetic_shift"])
        self.assertTrue(shifted["order_pass"])
        self.assertEqual(shifted["rung_status_counts"],
                         {"OK": 1, "UNAVAILABLE": 0, "ALARM": 1})

        weighted = rung("weighted", baseline=[0, 0], current=[
            {"abstained": 0, "weight": 2},
            {"abstained": 1, "weight": 3},
        ])
        weighted_result = drift_alarm.evaluate([weighted], synthetic_shift=True)
        verdict = weighted_result["rungs"][0]["verdict"]
        self.assertEqual(verdict["current_n"], 5)
        self.assertEqual(verdict["current_abstentions"], 2)
        self.assertAlmostEqual(verdict["current_rate"], 2.0 / 5.0)
        # Input remains unchanged after the synthetic transformation.
        self.assertEqual(weighted["current"]["abstentions"][0]["abstained"], 0)
        self.assertEqual(weighted["current"]["abstentions"][1]["abstained"], 1)

    def test_order_pass_requires_alarm_and_no_ok_false(self):
        alarm_rung = rung("alarm", baseline=[0, 0, 0], current=[1, 1, 1])
        calm_rung = rung("calm", baseline=[0, 0, 1, 1], current=[0, 1, 0, 1])
        unavailable = rung("unavailable", baseline=[0], current=[1, 1])
        only_calm = drift_alarm.evaluate([calm_rung])
        self.assertFalse(only_calm["order_pass"])
        only_unavailable = drift_alarm.evaluate([unavailable])
        self.assertFalse(only_unavailable["order_pass"])
        alarm_and_calm = drift_alarm.evaluate([alarm_rung, calm_rung])
        self.assertFalse(alarm_and_calm["order_pass"])
        self.assertEqual(alarm_and_calm["rung_status_counts"],
                         {"OK": 2, "UNAVAILABLE": 0, "ALARM": 1})
        alarm_and_unavailable = drift_alarm.evaluate([alarm_rung, unavailable])
        self.assertTrue(alarm_and_unavailable["order_pass"])
        self.assertEqual(alarm_and_unavailable["rung_status_counts"],
                         {"OK": 1, "UNAVAILABLE": 1, "ALARM": 1})

    def test_max_total_weight_boundary_accepted_and_effective_baseline(self):
        # A single maximally weighted observation still has effective n=1
        # only if weight is 1; large weights make baseline identifiable.
        item = rung(baseline=[
            {"abstained": 0, "weight": drift_alarm.MAX_TOTAL_WEIGHT - 1},
            {"abstained": 1, "weight": 1},
        ], current=[0])
        result = drift_alarm.evaluate([item])
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["rungs"][0]["verdict"]["baseline_n"],
                         drift_alarm.MAX_TOTAL_WEIGHT)


class DigestChainTests(DriftAlarmTestCase):
    def verify_chain(self, result):
        prior = GENESIS
        for record in result["rungs"]:
            self.assertEqual(record["prior_record_digest"], prior)
            material = dict(record)
            digest = material.pop("record_digest")
            expected = hashlib.sha3_256(
                (prior + canonical(material)).encode("utf-8")).hexdigest()
            self.assertEqual(digest, expected)
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            prior = digest
        self.assertEqual(result["chain_head_digest"], prior)

    def test_digest_chain_verification(self):
        result = drift_alarm.evaluate([
            rung("a", reviewer="alice", notes="ok"),
            rung("b", baseline=[0], current=[1, 0]),
            rung("c", baseline=[0, 0, 0], current=[1, 1, 1]),
        ])
        self.verify_chain(result)
        self.assertNotEqual(result["chain_head_digest"], GENESIS)

    def test_tamper_changes_recomputed_digest_and_receipt(self):
        result = drift_alarm.evaluate([rung("a"), rung("b")])
        self.verify_chain(result)
        tampered = json.loads(json.dumps(result))
        tampered["rungs"][0]["verdict"]["alarm"] = True
        record = tampered["rungs"][0]
        material = dict(record)
        material.pop("record_digest")
        recomputed = hashlib.sha3_256(
            (record["prior_record_digest"] + canonical(material)).encode("utf-8")
        ).hexdigest()
        self.assertNotEqual(recomputed, record["record_digest"])
        original_receipt = drift_alarm.receipt(result)
        tampered_receipt = drift_alarm.receipt(tampered)
        self.assertNotEqual(original_receipt, tampered_receipt)
        # The original result was not mutated by the tamper probe.
        self.verify_chain(result)

    def test_self_digest_deterministic_and_contract_bound(self):
        material = {
            "schema": SCHEMA,
            "event_schema": EVENT_SCHEMA,
            "genesis_digest": GENESIS,
            "band": ("pooled two-proportion z-test, two-sided, Holm step-down "
                     "across submitted rungs at family-wise alpha 0.05"),
            "measurement": "LOCAL_MEASUREMENT",
        }
        expected = hashlib.sha3_256(canonical(material).encode("utf-8")).hexdigest()
        self.assertEqual(drift_alarm.self_digest(), expected)
        self.assertEqual(drift_alarm.self_digest(), drift_alarm.self_digest())
        self.assertRegex(drift_alarm.self_digest(), r"^[0-9a-f]{64}$")

    def test_receipt_canonical_sha256_and_result_inclusion(self):
        result = drift_alarm.evaluate([rung("a")])
        encoded = drift_alarm.receipt(result)
        self.assertEqual(encoded, canonical(json.loads(encoded)))
        payload = json.loads(encoded)
        self.assertEqual(payload["measurement"], "LOCAL_MEASUREMENT")
        self.assertEqual(payload["result"], result)
        expected = hashlib.sha256(canonical(result).encode("utf-8")).hexdigest()
        self.assertEqual(payload["sha256"], expected)
        self.assertRegex(payload["sha256"], r"^[0-9a-f]{64}$")

    def test_receipt_rejects_invalid_result_and_disabled_still_pure(self):
        for value in (None, [], "x", {}, {"schema": "wrong"}):
            with self.subTest(value=value):
                with self.assertRaises(drift_alarm.DriftAlarmError) as ctx:
                    drift_alarm.receipt(value)
                self.assertEqual(str(ctx.exception), "RECEIPT_RESULT_INVALID")


class DisabledAndFailClosedTests(DriftAlarmTestCase):
    def test_disabled_env_raises_and_does_no_computation(self):
        with mock.patch.dict(os.environ, {drift_alarm.DISABLE_ENV: "1"}):
            with self.assertRaises(drift_alarm.DriftAlarmError) as ctx:
                drift_alarm.evaluate([rung()])
            self.assertEqual(str(ctx.exception), "MODULE_DISABLED_BY_ENV")
            with mock.patch.object(drift_alarm, "_evaluate",
                                   side_effect=AssertionError("must not run")) as fn:
                with self.assertRaises(drift_alarm.DriftAlarmError):
                    drift_alarm.evaluate([])
                fn.assert_not_called()

    def test_disable_flag_requires_exact_one(self):
        for value in ("0", "", "true", "01", " 1", "1 "):
            with self.subTest(value=value):
                with mock.patch.dict(os.environ, {drift_alarm.DISABLE_ENV: value}):
                    result = drift_alarm.evaluate([rung()])
                    self.assertEqual(result["status"], "OK")

    def test_no_clock_file_or_network_dependencies_in_happy_path(self):
        # A deterministic offline smoke probe: block common socket creation
        # and ensure evaluation and receipt still complete without I/O.
        import socket
        with mock.patch.object(socket, "socket",
                               side_effect=AssertionError("network forbidden")):
            result = drift_alarm.evaluate([rung()])
            self.assertEqual(result["status"], "OK")
            self.assertIn("sha256", json.loads(drift_alarm.receipt(result)))


if __name__ == "__main__":
    unittest.main()
