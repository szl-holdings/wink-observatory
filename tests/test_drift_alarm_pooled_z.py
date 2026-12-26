"""Pooled two-proportion z-test with Holm correction for backend.drift_alarm."""
import math
import unittest

from backend import drift_alarm


def rung(ident, baseline, current):
    return {"schema": drift_alarm.EVENT_SCHEMA, "rung_id": ident,
            "baseline": {"abstentions": baseline},
            "current": {"abstentions": current}}


def counts(ones, n):
    return [1] * ones + [0] * (n - ones)


def verdicts(result):
    return [record["verdict"] for record in result["rungs"]]


class PooledZTests(unittest.TestCase):
    def test_ten_of_hundred_vs_twenty_of_hundred_z_is_1_980(self):
        v = verdicts(drift_alarm.evaluate(
            [rung("r", counts(10, 100), counts(20, 100))]))[0]
        self.assertEqual(v["status"], "OK")
        self.assertAlmostEqual(v["pooled_rate"], 0.15)
        self.assertAlmostEqual(v["z_statistic"], 1.9802950859533488)
        self.assertAlmostEqual(v["p_value"], 0.04767038065616144)
        # Unadjusted two-sided 5% (m = 1): alarms.
        self.assertEqual(v["multiplicity_m"], 1)
        self.assertAlmostEqual(v["holm_threshold"], 0.05)
        self.assertTrue(v["alarm"])

    def test_same_case_across_four_rungs_does_not_alarm(self):
        result = drift_alarm.evaluate(
            [rung(f"r{i}", counts(10, 100), counts(20, 100)) for i in range(4)])
        for v in verdicts(result):
            self.assertAlmostEqual(v["z_statistic"], 1.9802950859533488)
            self.assertEqual(v["multiplicity_m"], 4)
            self.assertFalse(v["alarm"])
        self.assertEqual(result["rung_status_counts"]["ALARM"], 0)
        # Bonferroni critical value for m = 4 is about 2.498 > 1.980.
        crit = math.sqrt(2.0) * _erfcinv(0.05 / 4)
        self.assertAlmostEqual(crit, 2.4977, places=3)

    def test_holm_stops_at_first_non_rejection(self):
        strong = rung("strong", counts(5, 200), counts(60, 200))
        mid = rung("mid", counts(10, 100), counts(20, 100))
        weak = rung("weak", counts(48, 100), counts(52, 100))
        result = drift_alarm.evaluate([mid, weak, strong])
        by_id = {r["rung_id"]: r["verdict"] for r in result["rungs"]}
        self.assertTrue(by_id["strong"]["alarm"])
        self.assertEqual(by_id["strong"]["holm_rank"], 1)
        self.assertAlmostEqual(by_id["strong"]["holm_threshold"], 0.05 / 3)
        # mid has p ~ 0.0477 <= 0.05/2 = 0.025? No, so Holm stops there.
        self.assertEqual(by_id["mid"]["holm_rank"], 2)
        self.assertFalse(by_id["mid"]["alarm"])
        self.assertFalse(by_id["weak"]["alarm"])
        # Input order preserved.
        self.assertEqual([r["rung_id"] for r in result["rungs"]],
                         ["mid", "weak", "strong"])

    def test_holm_is_more_powerful_than_bonferroni_after_first_rejection(self):
        # Two strong shifts and one borderline: after rejecting the smallest
        # p at alpha/3, the next is compared with alpha/2.
        a = rung("a", counts(0, 100), counts(30, 100))
        b = rung("b", counts(0, 100), counts(28, 100))
        c = rung("c", counts(40, 100), counts(42, 100))
        vs = {r["rung_id"]: r["verdict"]
              for r in drift_alarm.evaluate([a, b, c])["rungs"]}
        self.assertTrue(vs["a"]["alarm"] and vs["b"]["alarm"])
        second = sorted(vs.values(), key=lambda v: v["holm_rank"])[1]
        self.assertAlmostEqual(second["holm_threshold"], 0.025)
        self.assertFalse(vs["c"]["alarm"])

    def test_unavailable_rungs_stay_in_family_size(self):
        result = drift_alarm.evaluate([
            rung("u", [0], [1]),
            rung("x", counts(10, 100), counts(20, 100)),
        ])
        vs = verdicts(result)
        self.assertEqual(vs[0]["status"], "UNAVAILABLE")
        self.assertIsNone(vs[0]["alarm"])
        self.assertEqual(vs[1]["multiplicity_m"], 2)
        self.assertAlmostEqual(vs[1]["holm_threshold"], 0.025)
        self.assertFalse(vs[1]["alarm"])

    def test_zero_pooled_variance_is_unavailable(self):
        for base, cur in (([1, 1, 1], [1, 1]), ([0, 0], [0, 0, 0])):
            with self.subTest(base=base):
                v = verdicts(drift_alarm.evaluate([rung("z", base, cur)]))[0]
                self.assertEqual(v["status"], "UNAVAILABLE")
                self.assertEqual(v["reason_codes"], ["ZERO_POOLED_VARIANCE"])
                self.assertIsNone(v["alarm"])
                self.assertIsNone(v["p_value"])

    def test_zero_denominator_still_rejected(self):
        result = drift_alarm.evaluate([rung("e", [], [1])])
        self.assertEqual(result["status"], "CONFIG_REJECTED")
        self.assertEqual(result["reason_codes"], ["BASELINE_EMPTY"])

    def test_weighted_counts_match_expanded_counts(self):
        weighted = rung("w", [{"abstained": 0, "weight": 90},
                              {"abstained": 1, "weight": 10}],
                        [{"abstained": 0, "weight": 80},
                         {"abstained": 1, "weight": 20}])
        plain = rung("w", counts(10, 100), counts(20, 100))
        vw = verdicts(drift_alarm.evaluate([weighted]))[0]
        vp = verdicts(drift_alarm.evaluate([plain]))[0]
        self.assertAlmostEqual(vw["z_statistic"], vp["z_statistic"])
        self.assertEqual(vw["alarm"], vp["alarm"])

    def test_direction_sign_and_determinism(self):
        down = verdicts(drift_alarm.evaluate(
            [rung("d", counts(20, 100), counts(10, 100))]))[0]
        self.assertLess(down["z_statistic"], 0)
        self.assertTrue(down["alarm"])  # two-sided
        items = [rung("d", counts(20, 100), counts(10, 100))]
        self.assertEqual(drift_alarm.receipt(drift_alarm.evaluate(items)),
                         drift_alarm.receipt(drift_alarm.evaluate(items)))

    def test_legacy_fields_retained(self):
        v = verdicts(drift_alarm.evaluate(
            [rung("r", [0, 0, 1, 1], [0, 1, 0, 1])]))[0]
        for key in ("sigma", "band", "alarm", "baseline_rate", "current_rate"):
            self.assertIn(key, v)
        self.assertEqual(v["test"], "pooled_two_proportion_z_holm")


def _erfcinv(y):
    # Inverse complementary error via bisection, test helper only.
    lo, hi = -10.0, 10.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if math.erfc(mid) > y:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


if __name__ == "__main__":
    unittest.main()
