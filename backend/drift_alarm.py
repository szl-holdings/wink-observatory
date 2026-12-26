#!/usr/bin/env python3
"""Abstention-rate drift alarm. Stdlib only. Fail-closed.

Per labeled evaluation rung, compares the abstention rate over a caller-
supplied baseline window of Bernoulli abstention indicators against a
caller-supplied current window with a pooled two-proportion z-test:

    p_hat = (x0 + x1) / (n0 + n1)
    SE    = sqrt(p_hat * (1 - p_hat) * (1/n0 + 1/n1))
    z     = (p1 - p0) / SE
    p     = 2 * (1 - Phi(|z|))            (two-sided)

Because one evaluate() call tests several rungs at once, the per-rung
p-values are adjusted with the Holm step-down procedure at family-wise
alpha = ALPHA (default 0.05). The family size m is the number of rungs
submitted in the call (predeclared by the caller), never reduced after
seeing results; UNAVAILABLE rungs stay in m, which is conservative. The
OK rungs are ordered by ascending p-value (ties keep input order); the
j-th (1-based) is rejected, i.e. alarms, only if every earlier one was
rejected and p_(j) <= ALPHA / (m - j + 1). Testing stops at the first
non-rejection. With m = 1 this is the plain two-sided 5% z-test.

If either window carries an explicit per-observation weight, weights are
used as frequency counts: x and n are weighted counts. The legacy
"sigma" (baseline sample standard deviation, ddof=1, unbiased
frequency-count correction) and "band" (sigma / sqrt(current_n)) fields
are still reported for compatibility, but they no longer decide the
alarm.

SOFTWARE. Pure deterministic math on caller-reviewed windows only. No
scores are produced: outputs are counts, rates, band values, test
statistics, digests, and alarm decisions only. No files, network, clock,
generation, or GPU job is touched. Unsigned, advisory, never promotes.
Fail-closed: insufficient baseline data (fewer than two baseline
observations, or fewer than two effective frequency-count observations)
yields an UNAVAILABLE verdict for that rung and never a guessed rate;
a pooled proportion of exactly 0 or 1 (zero pooled variance, z undefined)
is UNAVAILABLE with ZERO_POOLED_VARIANCE; zero denominators are rejected
with machine reason codes; non-finite values are rejected before any
dict construction; any invalid rung rejects the whole call atomically
with a machine reason code. UNAVAILABLE rungs carry no alarm verdict and
never count toward the synthetic-shift order-pass criterion; pass
requires at least one OK rung with alarm True and zero OK rungs with
alarm False.

Limits: the normal approximation is not exact for small samples; the
alarm does not establish drift cause, calibration, or safety; repeated
monitoring across separate calls (anytime looks) is not corrected here.

Order X3 (LAP115 final unified queue order 7): X3 / szl-observatory /
Deploy drift alarm: abstention-rate delta > sigma/sqrt(n) per rung /
Alarm fires on synthetic shift injection / 10h / Rollback: drop alarm.
The decision rule was later replaced by the pooled two-proportion
z-test with Holm correction described above.
Integration (owner-gated, not wired here): an owner-approved harness
would import backend.drift_alarm, feed reviewed baseline/current
windows per rung, and act on the returned alarm decisions. This module
is additive; it is not imported by any live serve path, claims no
live-service effect, and production deltas require owner-gated
challenge runs. Rollback for the order is simply to drop this alarm.

Disabled only via the documented env flag SZL_DRIFT_ALARM_DISABLED
(exact value "1"); evaluation then fails closed with
MODULE_DISABLED_BY_ENV and performs no computation.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re

SCHEMA = "szl.wink.drift_alarm/v1"
EVENT_SCHEMA = "szl.wink.drift_alarm.rung/v1"

DISABLE_ENV = "SZL_DRIFT_ALARM_DISABLED"

REQUIRED_RUNG_FIELDS = ("schema", "rung_id", "baseline", "current")
OPTIONAL_RUNG_FIELDS = ("reviewer", "notes")
ALLOWED_RUNG_FIELDS = REQUIRED_RUNG_FIELDS + OPTIONAL_RUNG_FIELDS

MAX_RUNGS = 10_000
MAX_WINDOW = 100_000
MAX_ID_LEN = 128
MAX_REVIEWER_LEN = 128
MAX_NOTES_LEN = 512
MAX_TOTAL_WEIGHT = 1_000_000_000

GENESIS_DIGEST = "0" * 64

ALPHA = 0.05  # family-wise significance level for the Holm-corrected z-test
TEST_NAME = "pooled_two_proportion_z_holm"

# Mirrors backend/validate.py and backend/abstention_refusal_split.py
# secret rejection; notes are checked with these patterns BEFORE any
# digest material is built. Reject, never redact-and-continue.
SECRET_PATTERNS = (
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)salad[-_]?api[-_]?key"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9_.\-]{20,}"),
    re.compile(r"(?i)private[_-]?key"),
    re.compile("-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


class DriftAlarmError(ValueError):
    """Raised on disabled-module and malformed-top-level calls only."""


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _reject_constant(_value):
    raise ValueError("NONFINITE_JSON_NUMBER")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("NONFINITE_JSON_NUMBER")
    return number


def _unique_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def load_rungs(raw: str) -> list:
    """Parser boundary. Duplicate JSON keys and non-finite numbers are
    rejected here (Python dict construction would silently last-win).
    Non-finite values are rejected before dict construction completes
    for the parsed payload. Raises ValueError with a machine reason
    code; never prose."""
    if not isinstance(raw, str):
        raise ValueError("RAW_NOT_STRING")
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_pairs,
                            parse_constant=_reject_constant,
                            parse_float=_finite_float)
    except (json.JSONDecodeError, RecursionError):
        # Parser prose must never leak as a machine reason code.
        raise ValueError("JSON_MALFORMED") from None
    except ValueError as exc:
        # Only hook-raised machine codes pass through unchanged.
        reason = str(exc)
        if reason not in {"NONFINITE_JSON_NUMBER", "DUPLICATE_JSON_KEY"}:
            reason = "JSON_MALFORMED"
        raise ValueError(reason) from None
    if not isinstance(parsed, list):
        raise ValueError("ROOT_NOT_LIST")
    return parsed


def _base(status, reason_codes, rungs, prior, counts=None):
    if counts is None:
        counts = {"OK": 0, "UNAVAILABLE": 0, "ALARM": 0}
    return {
        "schema": SCHEMA,
        "status": status,
        "reason_codes": list(reason_codes),
        "input_rung_count": 0,
        "accepted_rung_count": 0,
        "rung_status_counts": counts,
        "rungs": rungs,
        "chain_head_digest": prior,
        "synthetic": True,
        "gpu_job_launched": False,
        "caller_review_verified": False,
        "next_action": "correct_and_resubmit_reviewed_rungs",
    }


def _reject(reason: str) -> dict:
    out = _base("CONFIG_REJECTED", [reason], [], None)
    out["order_pass"] = False
    return out


def _unavailable_empty() -> dict:
    out = _base("UNAVAILABLE_EMPTY", ["EMPTY_INPUT"], [], None)
    out["next_action"] = "supply_reviewed_rungs"
    out["order_pass"] = False
    return out


def _ok(records, prior, counts) -> dict:
    out = _base("OK", [], records, prior, counts)
    out["input_rung_count"] = len(records)
    out["accepted_rung_count"] = len(records)
    out["next_action"] = "none"
    out["order_pass"] = counts["ALARM"] >= 1 and counts["OK"] == counts["ALARM"]
    return out


def _window(window, prefix):
    """Validate one window. Returns (abstentions, total_weight) as
    exact integers plus the weighted sample sigma, or an UNAVAILABLE
    marker when the baseline sample sigma is not identifiable."""
    if type(window) is not dict:
        raise ValueError(prefix + "_NOT_OBJECT")
    if set(window) != {"abstentions"}:
        raise ValueError(prefix + "_FIELDS_INVALID")
    observations = window["abstentions"]
    if type(observations) is not list:
        raise ValueError(prefix + "_ABSTENTIONS_NOT_LIST")
    if not observations:
        raise ValueError(prefix + "_EMPTY")
    if len(observations) > MAX_WINDOW:
        raise ValueError(prefix + "_TOO_LARGE")

    total = 0
    weighted_abstentions = 0
    sum_squares = 0
    for item in observations:
        # Non-finite and weight checks precede indicator dict reads.
        if type(item) is bool:
            raise ValueError(prefix + "_ABSTENTION_INVALID")
        if type(item) is int:
            indicator = item
            weight = 1
        elif type(item) is dict:
            if set(item) != {"abstained", "weight"}:
                raise ValueError(prefix + "_OBSERVATION_FIELDS_INVALID")
            indicator = item["abstained"]
            weight = item["weight"]
            if type(indicator) is bool or type(indicator) is not int:
                raise ValueError(prefix + "_ABSTENTION_INVALID")
            if (type(weight) is bool
                    or type(weight) not in (int, float)):
                raise ValueError(prefix + "_WEIGHT_INVALID")
            if type(weight) is float and not math.isfinite(weight):
                raise ValueError("NONFINITE_JSON_NUMBER")
            if weight <= 0 or weight != int(weight):
                raise ValueError(prefix + "_WEIGHT_INVALID")
            weight = int(weight)
        else:
            raise ValueError(prefix + "_ABSTENTION_INVALID")
        if indicator not in (0, 1):
            raise ValueError(prefix + "_ABSTENTION_INVALID")
        if total + weight > MAX_TOTAL_WEIGHT:
            raise ValueError(prefix + "_TOO_LARGE")
        total += weight
        if indicator == 1:
            weighted_abstentions += weight
        sum_squares += weight * indicator * indicator

    if total == 0:
        raise ValueError(prefix + "_ZERO_DENOMINATOR")
    return weighted_abstentions, total, sum_squares


def _band(baseline_stats, current_stats):
    """Return an UNAVAILABLE record body or an OK/alarm record body.
    No rate is guessed when the baseline is insufficient."""
    base_ones, base_n, base_squares = baseline_stats
    cur_ones, cur_n, _cur_squares = current_stats
    if base_n < 2:
        return {
            "status": "UNAVAILABLE",
            "reason_codes": ["INSUFFICIENT_BASELINE_DATA"],
            "baseline_abstentions": base_ones,
            "baseline_n": base_n,
            "baseline_rate": None,
            "current_abstentions": cur_ones,
            "current_n": cur_n,
            "current_rate": cur_ones / cur_n,
            "rate_delta": None,
            "absolute_rate_delta": None,
            "sigma": None,
            "band": None,
            "alarm": None,
        }
    baseline_rate = base_ones / base_n
    current_rate = cur_ones / cur_n
    delta = current_rate - baseline_rate
    # Unbiased frequency-count weighted sample variance (ddof=1).
    variance = ((base_squares - base_n * baseline_rate * baseline_rate)
                / (base_n - 1))
    if variance < 0.0:
        # Floating-point roundoff only; clamp to the exact zero floor.
        variance = 0.0
    sigma = math.sqrt(variance)
    band = sigma / math.sqrt(cur_n)
    absolute_delta = abs(delta)
    body = {
        "status": "OK",
        "reason_codes": [],
        "baseline_abstentions": base_ones,
        "baseline_n": base_n,
        "baseline_rate": baseline_rate,
        "current_abstentions": cur_ones,
        "current_n": cur_n,
        "current_rate": current_rate,
        "rate_delta": delta,
        "absolute_rate_delta": absolute_delta,
        "sigma": sigma,
        "band": band,
        "alarm": None,
    }
    pooled = (base_ones + cur_ones) / (base_n + cur_n)
    se_squared = pooled * (1.0 - pooled) * (1.0 / base_n + 1.0 / cur_n)
    if pooled <= 0.0 or pooled >= 1.0 or se_squared <= 0.0:
        # z is undefined when every observation in both windows is equal.
        body.update({
            "status": "UNAVAILABLE",
            "reason_codes": ["ZERO_POOLED_VARIANCE"],
            "z_statistic": None,
            "p_value": None,
        })
        return body
    z = delta / math.sqrt(se_squared)
    p_value = math.erfc(abs(z) / math.sqrt(2.0))  # 2 * (1 - Phi(|z|))
    body.update({
        "pooled_rate": pooled,
        "standard_error": math.sqrt(se_squared),
        "z_statistic": z,
        "p_value": min(1.0, p_value),
    })
    return body


def _holm(bodies, family_size, alpha=ALPHA):
    """Holm step-down decisions over the OK rung bodies, in place.

    family_size is the predeclared number of submitted rungs. Returns
    nothing; sets alarm, holm_rank and holm_threshold on each OK body."""
    tested = [(body["p_value"], index) for index, body in enumerate(bodies)
              if body["status"] == "OK"]
    tested.sort()
    still_rejecting = True
    for position, (p_value, index) in enumerate(tested, start=1):
        threshold = alpha / (family_size - position + 1)
        if still_rejecting and p_value <= threshold:
            alarm = True
        else:
            alarm = False
            still_rejecting = False
        bodies[index]["alarm"] = alarm
        bodies[index]["holm_rank"] = position
        bodies[index]["holm_threshold"] = threshold
    for body in bodies:
        if body["status"] != "OK":
            body["holm_rank"] = None
            body["holm_threshold"] = None
        body["multiplicity_m"] = family_size
        body["alpha"] = alpha
        body["test"] = TEST_NAME


def evaluate(rungs, synthetic_shift: bool = False) -> dict:
    """Atomic fail-closed evaluation over reviewed per-rung windows.

    synthetic_shift=True deterministically flips every current-window
    indicator (weights retained), a documented synthetic injection only;
    it never touches the baseline and never fabricates observations.
    Validation order: (1) list within MAX_RUNGS; (2) each rung in input
    order: object, field set, schema, id, reviewer, notes and secret
    patterns, then windows; (3) duplicate rung_id detection; (4) rates,
    band, alarm decision and sha3_256 digest chain. The first invalid
    rung rejects the whole call; no partial result is ever returned.
    """
    if os.environ.get(DISABLE_ENV) == "1":
        raise DriftAlarmError("MODULE_DISABLED_BY_ENV")
    if type(synthetic_shift) is not bool:
        return _reject("SYNTHETIC_SHIFT_INVALID")
    if rungs is None or type(rungs) is not list:
        return _reject("INPUT_NOT_LIST")
    if len(rungs) > MAX_RUNGS:
        return _reject("INPUT_NOT_LIST")
    if not rungs:
        return _unavailable_empty()

    try:
        return _evaluate(rungs, synthetic_shift)
    except ValueError as exc:
        reason = str(exc)
        if not reason or not reason.isascii():
            reason = "RUNG_INVALID"
        return _reject(reason)


def _evaluate(rungs, synthetic_shift):
    seen = set()
    records = []
    prior = GENESIS_DIGEST
    counts = {"OK": 0, "UNAVAILABLE": 0, "ALARM": 0}
    bodies = []
    pending = []

    for rung in rungs:
        if type(rung) is not dict:
            raise ValueError("RUNG_NOT_OBJECT")
        keys = set(rung)
        if any(f not in keys for f in REQUIRED_RUNG_FIELDS):
            raise ValueError("RUNG_MISSING_FIELDS")
        if keys - set(ALLOWED_RUNG_FIELDS):
            raise ValueError("RUNG_UNKNOWN_FIELDS")
        if rung.get("schema") != EVENT_SCHEMA:
            raise ValueError("SCHEMA_MISMATCH")

        ident = rung.get("rung_id")
        if (type(ident) is not str or not 1 <= len(ident) <= MAX_ID_LEN
                or not ident.strip() or ident != ident.strip()
                or any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF
                       for ch in ident)):
            raise ValueError("RUNG_ID_INVALID")
        reviewer = rung.get("reviewer")
        if reviewer is not None:
            if (type(reviewer) is not str
                    or not 1 <= len(reviewer) <= MAX_REVIEWER_LEN
                    or reviewer != reviewer.strip()
                    or any(0xD800 <= ord(ch) <= 0xDFFF for ch in reviewer)):
                raise ValueError("REVIEWER_INVALID")

        notes = rung.get("notes")
        if notes is not None:
            if (type(notes) is not str
                    or not 1 <= len(notes) <= MAX_NOTES_LEN
                    or any(0xD800 <= ord(ch) <= 0xDFFF for ch in notes)):
                raise ValueError("NOTES_INVALID")
            for pat in SECRET_PATTERNS:
                if pat.search(notes):
                    raise ValueError("NOTES_SECRET_SHAPED")

        baseline = _window(rung.get("baseline"), "BASELINE")
        current = _window(rung.get("current"), "CURRENT")
        if ident in seen:
            raise ValueError("DUPLICATE_RUNG_ID")
        seen.add(ident)
        if synthetic_shift:
            shifted = []
            for item in rung["current"]["abstentions"]:
                if type(item) is int:
                    shifted.append(1 - item)
                else:
                    shifted.append({"abstained": 1 - item["abstained"],
                                    "weight": item["weight"]})
            current = _window({"abstentions": shifted}, "CURRENT")

        bodies.append(_band(baseline, current))
        pending.append((ident, reviewer, notes))

    _holm(bodies, len(rungs))

    for body, (ident, reviewer, notes) in zip(bodies, pending):
        counts[body["status"]] += 1
        if body["alarm"] is True:
            counts["ALARM"] += 1
        record = {
            "rung_id": ident,
            "reviewer": reviewer,
            "notes": notes,
            "synthetic_shift": synthetic_shift,
            "verdict": body,
            "prior_record_digest": prior,
        }
        digest = hashlib.sha3_256(
            (prior + _canonical(record)).encode("utf-8")).hexdigest()
        record["record_digest"] = digest
        prior = digest
        records.append(record)

    return _ok(records, prior, counts)


def self_digest() -> str:
    """Deterministic receipt digest over the module's public contract.
    LOCAL_MEASUREMENT: this is a code/contract self-digest, not a
    benchmark, service measurement, or production drift observation."""
    material = {
        "schema": SCHEMA,
        "event_schema": EVENT_SCHEMA,
        "genesis_digest": GENESIS_DIGEST,
        "band": "pooled two-proportion z-test, two-sided, Holm step-down across submitted rungs at family-wise alpha 0.05",
        "measurement": "LOCAL_MEASUREMENT",
    }
    return hashlib.sha3_256(_canonical(material).encode("utf-8")).hexdigest()


def receipt(result: dict) -> str:
    """Canonical JSON receipt with a sha256 self-digest. The digest
    covers the canonical result object (excluding no fields, since the
    result carries no digest field) and is deterministic and offline."""
    if type(result) is not dict or result.get("schema") != SCHEMA:
        raise DriftAlarmError("RECEIPT_RESULT_INVALID")
    canonical = _canonical(result)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return _canonical({"measurement": "LOCAL_MEASUREMENT",
                       "result": result,
                       "sha256": digest})
