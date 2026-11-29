"""13 tests for the wr-0.1 reference checker + checkpoint correction.

Test 12 asserts the disclosed v0.1 chaining defect itself (it is a property
of the as-written spec, not a bug of this implementation). Test 13 proves
the checkpoint correction detects what the v0.1 chain cannot, while still
accepting a valid append. Stdlib unittest only.

Run from this directory's parent (witness-format/):
    python3 -m unittest discover -s tests -v
"""
import json
import unittest

from wr_format import (
    ValidationError, validate_record, validate_chain, sha256_file_digest,
    hmac_sha256_digest, verify_artifact, make_checkpoint,
    verify_against_checkpoint, load_jsonl,
)

H0 = sha256_file_digest(b"artifact-zero")
H1 = sha256_file_digest(b"artifact-one")


def row1():
    return {"v": "wr-0.1", "seq": 1, "id": "receipt-0001", "kind": "receipt",
            "alg": "sha256-file", "digest": H0, "bytes": 12,
            "t": "2026-11-29T12:00:00Z", "prev": None, "by": "SZL"}


def row2():
    return {"v": "wr-0.1", "seq": 2, "id": "receipt-0002", "kind": "receipt",
            "alg": "sha256-file", "digest": H1, "bytes": 12,
            "t": "2026-11-29T12:05:00Z", "prev": H0, "by": "SZL"}


class SchemaTests(unittest.TestCase):
    def test_01_valid_record_accepted(self):
        validate_record(row1())
        validate_record(row2())

    def test_02_extra_field_refused_not_trimmed(self):
        r = row1(); r["temperature"] = 37.5
        with self.assertRaises(ValidationError):
            validate_record(r)

    def test_03_missing_field_refused(self):
        r = row1(); del r["by"]
        with self.assertRaises(ValidationError):
            validate_record(r)

    def test_04_short_digest_refused(self):
        r = row1(); r["digest"] = "abc123"
        with self.assertRaises(ValidationError):
            validate_record(r)

    def test_05_uppercase_hex_digest_refused(self):
        r = row1(); r["digest"] = H0.upper()
        with self.assertRaises(ValidationError):
            validate_record(r)

    def test_06_kind_outside_enum_refused(self):
        r = row1(); r["kind"] = "measurement"
        with self.assertRaises(ValidationError):
            validate_record(r)

    def test_07_alg_outside_enum_refused(self):
        r = row1(); r["alg"] = "md5"
        with self.assertRaises(ValidationError):
            validate_record(r)

    def test_08_time_without_utc_z_refused(self):
        r = row1(); r["t"] = "2026-11-29T12:00:00+01:00"
        with self.assertRaises(ValidationError):
            validate_record(r)


class ChainTests(unittest.TestCase):
    def test_09_valid_two_row_chain_validates(self):
        validate_chain([row1(), row2()])

    def test_10_broken_prev_link_refused(self):
        r2 = row2(); r2["prev"] = sha256_file_digest(b"something-else")
        with self.assertRaises(ValidationError):
            validate_chain([row1(), r2])

    def test_11_seq_gap_refused(self):
        r2 = row2(); r2["seq"] = 3
        with self.assertRaises(ValidationError):
            validate_chain([row1(), r2])


class DefectAndCheckpointTests(unittest.TestCase):
    def _log_text(self, first_t):
        r1 = row1(); r1["t"] = first_t
        return json.dumps(r1) + "\n" + json.dumps(row2()) + "\n"

    def test_12_v01_defect_metadata_edit_leaves_chain_head_unchanged(self):
        """The disclosed defect, asserted as a property of the v0.1 spec:
        editing an early record's metadata changes no later digest and the
        final chain head, so a counterparty holding only (last seq, digest)
        cannot detect it."""
        before = [row1(), row2()]
        after = load_jsonl(self._log_text("2026-11-29T23:59:59Z"))
        validate_chain(after)  # still fully valid under v0.1
        self.assertEqual(before[-1]["digest"], after[-1]["digest"])
        self.assertNotEqual(before[0]["t"], after[0]["t"])

    def test_13_checkpoint_catches_edit_accepts_append_refuses_truncation(self):
        original = self._log_text("2026-11-29T12:00:00Z").encode("utf-8")
        cp = make_checkpoint(original, seq=2, holder="SZL", chain_id="wink-d1")

        # a) the same metadata edit the v0.1 chain missed is refused
        edited = self._log_text("2026-11-29T23:59:59Z").encode("utf-8")
        with self.assertRaises(ValidationError):
            verify_against_checkpoint(edited, cp, "SZL", "wink-d1")

        # b) a valid append after the checkpoint is accepted
        r3 = row2(); r3["seq"] = 3; r3["id"] = "receipt-0003"
        r3["prev"] = H1; r3["digest"] = sha256_file_digest(b"artifact-two")
        appended = original + json.dumps(r3).encode("utf-8") + b"\n"
        verify_against_checkpoint(appended, cp, "SZL", "wink-d1")

        # c) truncation below the witnessed sequence is refused
        with self.assertRaises(ValidationError):
            verify_against_checkpoint(
                json.dumps(row1()).encode("utf-8") + b"\n", cp, "SZL", "wink-d1")

        # d) a checkpoint from another holder/chain does not verify
        with self.assertRaises(ValidationError):
            verify_against_checkpoint(original, cp, "OTHER", "wink-d1")


class DigestModeTests(unittest.TestCase):
    def test_hmac_mode_consistency(self):
        d = hmac_sha256_digest(b"verdict=pass", b"key-one-per-project")
        self.assertEqual(d, hmac_sha256_digest(b"verdict=pass", b"key-one-per-project"))
        self.assertNotEqual(d, hmac_sha256_digest(b"verdict=fail", b"key-one-per-project"))

    def test_verify_artifact_file_mode(self):
        r = row1()
        self.assertTrue(verify_artifact(r, b"artifact-zero"))
        self.assertFalse(verify_artifact(r, b"artifact-tampered"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
