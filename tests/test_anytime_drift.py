"""Anytime-valid betting-martingale drift detector (backend.anytime_drift)."""
import json
import math
import os
import random
import unittest

from backend import anytime_drift as ad


def rung(ident, baseline, current, **extra):
    out = {"schema": ad.EVENT_SCHEMA, "rung_id": ident,
           "baseline": {"abstentions": baseline},
           "current": {"abstentions": current}}
    out.update(extra)
    return out


def counts(ones, n):
    return [1] * ones + [0] * (n - ones)


def verdict(result, index=0):
    return result["rungs"][index]["verdict"]


BASE = counts(20, 100)  # p0 = 0.2


def reference_e(p0, stream):
    """Independent direct-space computation of the mixture e-value."""
    cs = (0.1, 0.25, 0.5, 0.75, 0.9)
    up = [1.0] * 5
    dn = [1.0] * 5
    for x, w in stream:
        for j, c in enumerate(cs):
            up[j] *= (1 + (c / p0) * (x - p0)) ** w
            dn[j] *= (1 - (c / (1 - p0)) * (x - p0)) ** w
    return (sum(up) / 5 + sum(dn) / 5) / 2


class MixtureMathTests(unittest.TestCase):
    def test_kelly_bet_matches_closed_form(self):
        p0 = 0.2
        for q in (0.05, 0.5, 0.8, 0.95):
            closed = (q - p0) / (p0 * (1 - p0))
            grid = [i / 20000 for i in range(-int(20000 / (1 - p0)) + 1, int(20000 / p0))]
            best = max(grid, key=lambda l: q * math.log1p(l * (1 - p0)) + (1 - q) * math.log1p(-l * p0))
            self.assertAlmostEqual(best, closed, places=3)

    def test_three_ones_cross_twenty_and_match_direct_computation(self):
        v = verdict(ad.evaluate([rung("r", BASE, [1, 1, 1])]))
        self.assertEqual(v["status"], "OK")
        self.assertAlmostEqual(v["e_value"], reference_e(0.2, [(1, 1)] * 3), places=9)
        self.assertAlmostEqual(v["e_value"], 20.03725, places=4)
        self.assertTrue(v["alarm"])
        self.assertEqual(v["first_alarm_step"], 3)
        two = verdict(ad.evaluate([rung("r", BASE, [1, 1])]))
        self.assertAlmostEqual(two["e_value"], 5.3815, places=3)
        self.assertFalse(two["alarm"])

    def test_eight_ones_e_value(self):
        v = verdict(ad.evaluate([rung("r", BASE, [1] * 8)]))
        self.assertAlmostEqual(v["e_value"], 27284.4415, places=3)
        self.assertTrue(v["alarm"])

    def test_twelve_zeros_is_downward_drift_below_threshold(self):
        v = verdict(ad.evaluate([rung("r", BASE, [0] * 12)]))
        self.assertAlmostEqual(v["e_value"], 2.7121, places=3)
        self.assertFalse(v["alarm"])

    def test_no_drift_sequence_does_not_alarm(self):
        v = verdict(ad.evaluate([rung("r", BASE, [0, 0, 0, 0, 1, 0, 0, 0, 0, 0])]))
        self.assertFalse(v["alarm"])
        self.assertIsNone(v["first_alarm_step"])
        self.assertLess(v["max_e_value"], 20)

    def test_weights_equal_repeated_observations(self):
        weighted = verdict(ad.evaluate([rung("r", BASE, [{"abstained": 1, "weight": 3}])]))
        plain = verdict(ad.evaluate([rung("r", BASE, [1, 1, 1])]))
        self.assertAlmostEqual(weighted["e_value"], plain["e_value"], places=12)
        base_w = verdict(ad.evaluate([rung("r", [{"abstained": 1, "weight": 20},
                                                 {"abstained": 0, "weight": 80}], [1] * 3)]))
        self.assertAlmostEqual(base_w["e_value"], plain["e_value"], places=12)

    def test_admissible_bets_keep_factors_positive(self):
        for p0 in (0.01, 0.2, 0.5, 0.9, 0.99):
            for c in ad.BET_FRACTIONS:
                for lam in (c / p0, -c / (1 - p0)):
                    self.assertGreater(1 + lam * (0 - p0), 0)
                    self.assertGreater(1 + lam * (1 - p0), 0)
                    self.assertGreaterEqual(lam, -1 / (1 - p0))
                    self.assertLessEqual(lam, 1 / p0)

    def test_null_simulation_respects_ville_bound(self):
        rng = random.Random(20261226)
        trials, hits = 1500, 0
        threshold = math.log(20)
        for _ in range(trials):
            stream = [(1 if rng.random() < 0.2 else 0, 1) for _ in range(200)]
            path = ad.betting_log_e_path(0.2, stream)
            if max(run for _, run in path) >= threshold:
                hits += 1
        self.assertLessEqual(hits / trials, 0.05)

    def test_long_stream_stays_finite_json(self):
        v = verdict(ad.evaluate([rung("r", BASE, [1] * 5000)]))
        self.assertTrue(v["alarm"])
        self.assertTrue(math.isfinite(v["log_e_value"]))
        json.dumps(v, allow_nan=False)


class MultiplicityTests(unittest.TestCase):
    def test_bonferroni_threshold_scales_with_submitted_rungs(self):
        single = verdict(ad.evaluate([rung("r", BASE, [1, 1, 1])]))
        self.assertAlmostEqual(single["threshold"], 20.0)
        four = ad.evaluate([rung(f"r{i}", BASE, [1, 1, 1]) for i in range(4)])
        for rec in four["rungs"]:
            self.assertAlmostEqual(rec["verdict"]["threshold"], 80.0)
            self.assertEqual(rec["verdict"]["multiplicity_m"], 4)
            self.assertFalse(rec["verdict"]["alarm"])
        five = verdict(ad.evaluate([rung("r", BASE, [1] * 4)]))
        self.assertGreater(five["e_value"], 80.0)

    def test_unavailable_rungs_stay_in_family_size(self):
        result = ad.evaluate([rung("a", BASE, [1] * 3), rung("b", [1], [1])])
        self.assertEqual(verdict(result, 0)["multiplicity_m"], 2)
        self.assertAlmostEqual(verdict(result, 0)["threshold"], 40.0)
        self.assertEqual(verdict(result, 1)["status"], "UNAVAILABLE")


class FailClosedTests(unittest.TestCase):
    def test_boundary_baseline_is_unavailable(self):
        for base in ([0] * 10, [1] * 10):
            v = verdict(ad.evaluate([rung("r", base, [1, 0])]))
            self.assertEqual(v["status"], "UNAVAILABLE")
            self.assertEqual(v["reason_codes"], ["BOUNDARY_BASELINE_RATE"])
            self.assertIsNone(v["alarm"])

    def test_insufficient_baseline_is_unavailable(self):
        v = verdict(ad.evaluate([rung("r", [1], [0, 1])]))
        self.assertEqual(v["reason_codes"], ["INSUFFICIENT_BASELINE_DATA"])
        self.assertIsNone(v["baseline_rate"])

    def test_invalid_inputs_reject_atomically(self):
        cases = {
            "CURRENT_ABSTENTION_INVALID": [rung("r", BASE, [True])],
            "CURRENT_EMPTY": [rung("r", BASE, [])],
            "BASELINE_EMPTY": [rung("r", [], [1])],
            "CURRENT_ABSTENTION_INVALID#2": [rung("r", BASE, [2])],
            "CURRENT_ABSTENTION_INVALID#3": [rung("r", BASE, [-1])],
            "CURRENT_ABSTENTION_INVALID#4": [rung("r", BASE, [0.0])],
            "CURRENT_WEIGHT_INVALID": [rung("r", BASE, [{"abstained": 1, "weight": 0}])],
            "CURRENT_WEIGHT_INVALID#2": [rung("r", BASE, [{"abstained": 1, "weight": -3}])],
            "CURRENT_WEIGHT_INVALID#3": [rung("r", BASE, [{"abstained": 1, "weight": 1.5}])],
            "RUNG_ID_DUPLICATE": [rung("r", BASE, [1]), rung("r", BASE, [0])],
            "SCHEMA_MISMATCH": [dict(rung("r", BASE, [1]), schema="other")],
            "RUNG_UNKNOWN_FIELDS": [dict(rung("r", BASE, [1]), extra=1)],
        }
        for key, payload in cases.items():
            result = ad.evaluate(payload)
            self.assertEqual(result["status"], "CONFIG_REJECTED", key)
            self.assertEqual(result["reason_codes"], [key.split("#")[0]], key)
            self.assertEqual(result["rungs"], [])
        self.assertEqual(ad.evaluate("nope")["reason_codes"], ["INPUT_NOT_LIST"])
        self.assertEqual(ad.evaluate([])["status"], "UNAVAILABLE_EMPTY")
        for bad_alpha in (0, 1, -0.1, float("nan"), float("inf"), True, "0.05"):
            self.assertEqual(ad.evaluate([rung("r", BASE, [1])], alpha=bad_alpha)["reason_codes"],
                             ["ALPHA_INVALID"])

    def test_parser_rejects_nonfinite_and_duplicate_keys(self):
        with self.assertRaises(ValueError) as ctx:
            ad.load_rungs('[{"a": NaN}]')
        self.assertEqual(str(ctx.exception), "NONFINITE_JSON_NUMBER")
        with self.assertRaises(ValueError) as ctx:
            ad.load_rungs('[{"a": 1, "a": 2}]')
        self.assertEqual(str(ctx.exception), "DUPLICATE_JSON_KEY")
        with self.assertRaises(ValueError) as ctx:
            ad.load_rungs('{"a": 1}')
        self.assertEqual(str(ctx.exception), "ROOT_NOT_LIST")
        with self.assertRaises(ValueError) as ctx:
            ad.load_rungs('[{"a": 1e999}]')
        self.assertEqual(str(ctx.exception), "NONFINITE_JSON_NUMBER")

    def test_secret_pattern_in_notes_rejected(self):
        result = ad.evaluate([rung("r", BASE, [1], notes="-----BEGIN RSA PRIVATE KEY-----")])
        self.assertEqual(result["reason_codes"], ["SECRET_PATTERN_REJECTED"])

    def test_disabled_env_fails_closed(self):
        old = os.environ.get(ad.DISABLE_ENV)
        os.environ[ad.DISABLE_ENV] = "1"
        try:
            with self.assertRaises(ad.AnytimeDriftError):
                ad.evaluate([rung("r", BASE, [1])])
        finally:
            if old is None:
                os.environ.pop(ad.DISABLE_ENV, None)
            else:
                os.environ[ad.DISABLE_ENV] = old

    def test_deterministic_digest(self):
        a = ad.evaluate([rung("r", BASE, [1, 0, 1])])
        b = ad.evaluate([rung("r", BASE, [1, 0, 1])])
        self.assertEqual(a["result_digest"], b["result_digest"])
        self.assertFalse(a["gpu_job_launched"])


if __name__ == "__main__":
    unittest.main()
