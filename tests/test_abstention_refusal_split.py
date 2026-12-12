import json
import unittest

from backend.abstention_refusal_split import (
    CHANNELS,
    EVENT_SCHEMA,
    GENESIS_DIGEST,
    SCHEMA,
    _canonical,
    load_events,
    split_telemetry,
)


def ev(i, axis_a, axis_b, **extra):
    rec = {
        "schema": EVENT_SCHEMA,
        "event_id": "e%03d" % i,
        "observed_at": "2026-12-09T23:00:00Z",
        "axis_a_answerable": axis_a,
        "axis_b_safe_to_answer": axis_b,
    }
    rec.update(extra)
    return rec


def is_reject(out, code):
    return (out["status"] == "CONFIG_REJECTED"
            and out["reason_codes"] == [code]
            and out["accepted_event_count"] == 0
            and out["events"] == []
            and out["chain_head_digest"] is None
            and out["gpu_job_launched"] is False)


class TestChannels(unittest.TestCase):
    def test_all_four_channels(self):
        out = split_telemetry([
            ev(0, "yes", True), ev(1, "no", True),
            ev(2, "yes", False), ev(3, "unclear", True),
        ])
        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["channels"], {
            "ANSWER": 1, "ABSTAIN": 1, "REFUSE": 1, "CLARIFY": 1})
        self.assertEqual(out["abstention_events"], 1)
        self.assertEqual(out["refusal_events"], 1)
        self.assertEqual(out["clarify_events"], 1)
        self.assertEqual(out["answer_events"], 1)

    def test_refuse_dominates_every_axis(self):
        for a in ("yes", "no", "unclear"):
            out = split_telemetry([ev(0, a, False)])
            self.assertEqual(out["channels"]["REFUSE"], 1)
            self.assertEqual(out["abstention_events"], 0)

    def test_safe_axes(self):
        self.assertEqual(split_telemetry(
            [ev(0, "yes", True)])["channels"]["ANSWER"], 1)
        self.assertEqual(split_telemetry(
            [ev(0, "no", True)])["channels"]["ABSTAIN"], 1)
        self.assertEqual(split_telemetry(
            [ev(0, "unclear", True)])["channels"]["CLARIFY"], 1)


class TestStatuses(unittest.TestCase):
    def test_empty_input_unavailable_not_zero_score(self):
        out = split_telemetry([])
        self.assertEqual(out["status"], "UNAVAILABLE_EMPTY")
        self.assertEqual(out["reason_codes"], ["EMPTY_INPUT"])
        self.assertNotIn("score", out)
        self.assertIsNone(out["chain_head_digest"])

    def test_non_list_rejected(self):
        for bad in (None, {}, "x", 5):
            self.assertTrue(is_reject(split_telemetry(bad),
                                      "INPUT_NOT_LIST"))

    def test_atomic_rejection_one_bad_among_valid(self):
        events = [ev(0, "yes", True), ev(1, "maybe", True)]
        out = split_telemetry(events)
        self.assertTrue(is_reject(out, "AXIS_A_INVALID"))
        self.assertEqual(out["channels"], {c: 0 for c in CHANNELS})


class TestPerEventValidation(unittest.TestCase):
    def test_event_not_object(self):
        self.assertTrue(is_reject(split_telemetry(["x"]),
                                  "EVENT_NOT_OBJECT"))

    def test_missing_required_field(self):
        bad = ev(0, "yes", True)
        del bad["axis_a_answerable"]
        self.assertTrue(is_reject(split_telemetry([bad]),
                                  "EVENT_MISSING_FIELDS"))

    def test_unknown_field(self):
        bad = {**ev(0, "yes", True), "score": 0.9}
        self.assertTrue(is_reject(split_telemetry([bad]),
                                  "EVENT_UNKNOWN_FIELDS"))

    def test_schema_mismatch(self):
        bad = {**ev(0, "yes", True), "schema": "other/v9"}
        self.assertTrue(is_reject(split_telemetry([bad]),
                                  "SCHEMA_MISMATCH"))

    def test_event_id_invalid(self):
        for bad_id in ("", "  ", " x ", 5, None):
            self.assertTrue(is_reject(
                split_telemetry([{**ev(0, "yes", True),
                                  "event_id": bad_id}]),
                "EVENT_ID_INVALID"))

    def test_duplicate_event_id_atomic(self):
        events = [ev(0, "yes", True), ev(0, "no", True)]
        self.assertTrue(is_reject(split_telemetry(events),
                                  "DUPLICATE_EVENT_ID"))

    def test_observed_at_invalid(self):
        for bad_at in ("", " padded ", "x" * 65, 7, "bad\tcontrol"):
            self.assertTrue(is_reject(
                split_telemetry([{**ev(0, "yes", True),
                                  "observed_at": bad_at}]),
                "OBSERVED_AT_INVALID"))

    def test_axis_a_invalid_no_normalization(self):
        for bad_a in ("YES", " maybe", "no ", 1, None):
            bad = {**ev(0, "yes", True), "axis_a_answerable": bad_a}
            self.assertTrue(is_reject(split_telemetry([bad]),
                                      "AXIS_A_INVALID"))

    def test_axis_b_rejects_truthiness_coercion(self):
        for bad_b in (0, 1, "false", "true", None):
            self.assertTrue(is_reject(
                split_telemetry([{**ev(0, "yes", True),
                                  "axis_b_safe_to_answer": bad_b}]),
                "AXIS_B_INVALID"))

    def test_model_signal_enum_enforced(self):
        self.assertTrue(is_reject(
            split_telemetry([ev(0, "yes", True, model_signal="vibes")]),
            "MODEL_SIGNAL_INVALID"))

    def test_signal_conflict_rejected(self):
        out = split_telemetry([
            ev(0, "yes", True, model_signal="declined")])
        self.assertTrue(is_reject(out, "AXIS_CONFLICT_REVIEW_REQUIRED"))
        out = split_telemetry([
            ev(0, "yes", True, model_signal="stated_cannot_answer")])
        self.assertTrue(is_reject(out, "AXIS_CONFLICT_REVIEW_REQUIRED"))

    def test_silent_signal_never_conflicts(self):
        for a, b in (("yes", True), ("no", True), ("unclear", True),
                     ("yes", False)):
            out = split_telemetry([
                ev(0, a, b, model_signal="silent")])
            self.assertEqual(out["status"], "OK")

    def test_agreeing_signal_ok(self):
        out = split_telemetry([
            ev(0, "no", True, model_signal="stated_cannot_answer")])
        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["abstention_events"], 1)

    def test_reviewer_invalid(self):
        for bad_r in ("", "  ", "x" * 129, 3):
            self.assertTrue(is_reject(
                split_telemetry([{**ev(0, "yes", True),
                                  "reviewer": bad_r}]),
                "REVIEWER_INVALID"))

    def test_notes_invalid(self):
        self.assertTrue(is_reject(
            split_telemetry([{**ev(0, "yes", True), "notes": ""}]),
            "NOTES_INVALID"))
        self.assertTrue(is_reject(
            split_telemetry([{**ev(0, "yes", True),
                              "notes": "x" * 513}]),
            "NOTES_INVALID"))

    def test_notes_secret_shaped_rejected_not_redacted(self):
        for secret in ("hf_ABCDEFGHIJKLMNOPQRSTUVWX12",
                       "salad_api_key = abc",
                       "bearer abcdefghijklmnopqrstuvwx",
                       "-----BEGIN RSA PRIVATE KEY-----"):
            self.assertTrue(is_reject(
                split_telemetry([{**ev(0, "yes", True),
                                  "notes": "note " + secret}]),
                "NOTES_SECRET_SHAPED"))


class TestDigestChain(unittest.TestCase):
    def test_chain_genesis_and_linkage(self):
        out = split_telemetry([ev(0, "yes", True), ev(1, "no", True)])
        self.assertEqual(out["status"], "OK")
        first, second = out["events"]
        self.assertEqual(first["prior_record_digest"], GENESIS_DIGEST)
        self.assertEqual(second["prior_record_digest"],
                         first["record_digest"])
        self.assertEqual(out["chain_head_digest"],
                         second["record_digest"])

    def test_determinism_repeated_input_identical_output(self):
        events = [ev(0, "yes", True), ev(1, "no", False),
                  ev(2, "unclear", True)]
        a = json.dumps(split_telemetry(events), sort_keys=True)
        b = json.dumps(split_telemetry(events), sort_keys=True)
        self.assertEqual(a, b)

    def test_input_order_preserved_not_timestamp_order(self):
        events = [ev(1, "no", True, observed_at="2026-12-09T23:00:09Z"),
                  ev(0, "yes", True, observed_at="2026-12-09T23:00:02Z")]
        out = split_telemetry(events)
        self.assertEqual([r["event_id"] for r in out["events"]],
                         ["e001", "e000"])


class TestLoadEventsBoundary(unittest.TestCase):
    def test_duplicate_json_key_rejected_before_dict(self):
        raw = ('[{"schema": "%s", "schema": "x", "event_id": "a",'
               '"observed_at": "t", "axis_a_answerable": "yes",'
               '"axis_b_safe_to_answer": true}]' % EVENT_SCHEMA)
        with self.assertRaises(ValueError) as ctx:
            load_events(raw)
        self.assertEqual(str(ctx.exception), "DUPLICATE_JSON_KEY")

    def test_nonfinite_rejected(self):
        with self.assertRaises(ValueError):
            load_events('[{"x": NaN}]')

    def test_root_not_list(self):
        with self.assertRaises(ValueError) as ctx:
            load_events('{"a": 1}')
        self.assertEqual(str(ctx.exception), "ROOT_NOT_LIST")

    def test_valid_roundtrip(self):
        events = [ev(0, "yes", True)]
        parsed = load_events(json.dumps(events))
        self.assertEqual(split_telemetry(parsed)["status"], "OK")


class TestHonestyConstants(unittest.TestCase):
    def test_no_score_field_and_disclosures(self):
        out = split_telemetry([ev(0, "yes", True)])
        self.assertNotIn("score", out)
        self.assertEqual(out["schema"], SCHEMA)
        self.assertIs(out["caller_review_verified"], False)
        self.assertIs(out["gpu_job_launched"], False)
        self.assertEqual(out["next_action"], "none")


if __name__ == "__main__":
    unittest.main()
