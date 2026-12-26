#!/usr/bin/env python3
"""Anytime-valid betting-martingale abstention drift detector. Stdlib only.

Sits alongside backend.drift_alarm (pooled two-proportion z-test with Holm
correction). That fixed-horizon test is valid for one look; re-running it
every time new observations arrive (peeking / optional stopping) inflates
the false-alarm rate. This module instead builds a nonnegative test
supermartingale (an e-process) and alarms on its running maximum, which
Ville's inequality controls at every time simultaneously:

    P(sup_t E_t >= 1/alpha) <= alpha     under the null.

MATH. For one rung, the baseline window gives the reference abstention
rate p0 = x0 / n0 (weighted counts when weights are present). The current
window is treated as an ordered stream X_1, X_2, ... in {0, 1}. For a
fixed bet lambda the capital process is

    K_t(lambda) = prod_{i<=t} (1 + lambda * (X_i - p0)) ** w_i

(w_i is the observation's integer frequency weight, default 1). A constant
lambda is predictable, so when the X_i are i.i.d. Bernoulli(p0),
E[1 + lambda (X_i - p0)] = 1 and K_t(lambda) is a nonnegative martingale
starting at 1, hence an e-process.

Admissible bets keep every factor nonnegative for X in {0, 1}:
    X = 0: 1 - lambda p0 >= 0        -> lambda <= 1 / p0
    X = 1: 1 + lambda (1 - p0) >= 0  -> lambda >= -1 / (1 - p0)
The log-optimal (Kelly) bet against an alternative Bernoulli(q) solves
d/dlambda [q log(1 + lambda (1 - p0)) + (1 - q) log(1 - lambda p0)] = 0,
which gives lambda*(q) = (q - p0) / (p0 (1 - p0)).

Two-sided mixture. With fractions C = (0.1, 0.25, 0.5, 0.75, 0.9):
    upward   bets  lambda = c / p0          (toward a higher rate)
    downward bets  lambda = -c / (1 - p0)   (toward a lower rate)
    E_t = ( mean_c K_t(c / p0) + mean_c K_t(-c / (1 - p0)) ) / 2
An average of e-processes is an e-process, so E_t is one. Every fraction
is < 1, so every factor is strictly positive and logs are finite.

Multiple rungs. m is the number of rungs submitted in the call
(predeclared, never reduced after seeing results; UNAVAILABLE rungs stay
in m). Each rung alarms when max_{t<=T} E_t >= m / alpha, i.e. its level
is alpha / m. By the union bound and Ville, the probability that ANY rung
ever crosses is <= sum_r alpha / m = alpha, under arbitrary dependence
between rungs. Default alpha = 0.05.

SCOPE OF THE GUARANTEE. Validity is conditional on the reference p0 being
the true pre-drift abstention probability and on current observations
being i.i.d. Bernoulli(p0) under the null. p0 is estimated from a finite
baseline, so baseline estimation error is not absorbed by Ville's
inequality; a longer baseline makes the plug-in closer to the truth but
this module does not certify that. It is a conditional anytime-valid
test, not an unconditional one. Advisory only; never promotes.

FAIL-CLOSED. Baseline with fewer than 2 effective observations is
UNAVAILABLE (INSUFFICIENT_BASELINE_DATA). A baseline rate of exactly 0 or
1 is UNAVAILABLE (BOUNDARY_BASELINE_RATE): the admissible interval is
unbounded on one side and the plug-in null is degenerate. Empty windows,
non-finite values, booleans, non-integer or non-positive weights, and
malformed fields reject the whole call atomically with a machine reason
code. No NaN or Infinity is ever emitted.

SOFTWARE. Pure deterministic math on caller-supplied windows. No files,
network, clock, generation, or GPU job. Disabled only via
SZL_ANYTIME_DRIFT_DISABLED=1, which fails closed with
MODULE_DISABLED_BY_ENV.

Refs: Ville (1939); Shafer (2021) "Testing by betting", JRSS-A 184(2);
Waudby-Smith & Ramdas (2024) "Estimating means of bounded random
variables by betting", JRSS-B 86(1); Ramdas, Grunwald, Vovk & Shafer
(2023) "Game-theoretic statistics and safe anytime-valid inference",
Statistical Science 38(4); Howard, Ramdas, McAuliffe & Sekhon (2021)
time-uniform confidence sequences, Annals of Statistics 49(2).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re

SCHEMA = "szl.wink.anytime_drift/v1"
EVENT_SCHEMA = "szl.wink.anytime_drift.rung/v1"
DISABLE_ENV = "SZL_ANYTIME_DRIFT_DISABLED"

REQUIRED_RUNG_FIELDS = ("schema", "rung_id", "baseline", "current")
OPTIONAL_RUNG_FIELDS = ("reviewer", "notes")
ALLOWED_RUNG_FIELDS = REQUIRED_RUNG_FIELDS + OPTIONAL_RUNG_FIELDS

MAX_RUNGS = 10_000
MAX_WINDOW = 100_000
MAX_ID_LEN = 128
MAX_REVIEWER_LEN = 128
MAX_NOTES_LEN = 512
MAX_TOTAL_WEIGHT = 1_000_000_000

ALPHA = 0.05
BET_FRACTIONS = (0.1, 0.25, 0.5, 0.75, 0.9)
TEST_NAME = "two_sided_mixture_betting_martingale_ville_bonferroni"
GUARANTEE = ("conditional anytime-valid: P(any rung ever alarms) <= alpha "
             "when each baseline rate equals the true pre-drift rate and "
             "current observations are i.i.d. Bernoulli at that rate")

SECRET_PATTERNS = (
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9_.\-]{20,}"),
    re.compile(r"(?i)private[_-]?key"),
    re.compile("-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


class AnytimeDriftError(ValueError):
    """Raised on disabled-module calls only."""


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
    """Strict JSON parser boundary: duplicate keys and non-finite numbers
    are rejected with machine reason codes."""
    if not isinstance(raw, str):
        raise ValueError("RAW_NOT_STRING")
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_pairs,
                            parse_constant=_reject_constant,
                            parse_float=_finite_float)
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("JSON_MALFORMED") from None
    except ValueError as exc:
        reason = str(exc)
        if reason not in {"NONFINITE_JSON_NUMBER", "DUPLICATE_JSON_KEY"}:
            reason = "JSON_MALFORMED"
        raise ValueError(reason) from None
    if not isinstance(parsed, list):
        raise ValueError("ROOT_NOT_LIST")
    return parsed


def _window(window, prefix):
    """Validate one window; return ordered list of (indicator, weight)."""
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
    out = []
    total = 0
    for item in observations:
        if type(item) is bool:
            raise ValueError(prefix + "_ABSTENTION_INVALID")
        if type(item) is int:
            indicator, weight = item, 1
        elif type(item) is dict:
            if set(item) != {"abstained", "weight"}:
                raise ValueError(prefix + "_OBSERVATION_FIELDS_INVALID")
            indicator = item["abstained"]
            weight = item["weight"]
            if type(indicator) is bool or type(indicator) is not int:
                raise ValueError(prefix + "_ABSTENTION_INVALID")
            if type(weight) is bool or type(weight) not in (int, float):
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
        total += weight
        if total > MAX_TOTAL_WEIGHT:
            raise ValueError(prefix + "_TOO_LARGE")
        out.append((indicator, weight))
    return out


def _logsumexp(values):
    top = max(values)
    if top == float("-inf"):
        return top
    return top + math.log(sum(math.exp(v - top) for v in values))


def betting_log_e_path(p0: float, stream) -> list:
    """Log of the two-sided mixture e-value after each stream element.

    stream is a sequence of (indicator, weight). Returns a list of
    (log_e_t, log_max_e_t) pairs, one per element, in order."""
    if not (0.0 < p0 < 1.0):
        raise ValueError("BASELINE_RATE_NOT_INTERIOR")
    up = [c / p0 for c in BET_FRACTIONS]
    down = [-c / (1.0 - p0) for c in BET_FRACTIONS]
    log_up = [0.0] * len(up)
    log_down = [0.0] * len(down)
    k = math.log(len(BET_FRACTIONS))
    path = []
    running = float("-inf")  # log of max E_t over observed steps
    for indicator, weight in stream:
        x = float(indicator)
        log_up = [a + weight * math.log1p(l * (x - p0)) for a, l in zip(log_up, up)]
        log_down = [a + weight * math.log1p(l * (x - p0)) for a, l in zip(log_down, down)]
        log_e = _logsumexp([_logsumexp(log_up) - k, _logsumexp(log_down) - k]) - math.log(2.0)
        running = max(running, log_e)
        path.append((log_e, running))
    return path


def _finite_exp(log_value):
    """exp that never returns inf: returns None when the value overflows."""
    try:
        value = math.exp(log_value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _kelly(q, p0):
    return (q - p0) / (p0 * (1.0 - p0))


def _body(baseline, current, alpha_rung, log_threshold):
    base_n = sum(w for _, w in baseline)
    base_ones = sum(w for x, w in baseline if x == 1)
    cur_n = sum(w for _, w in current)
    cur_ones = sum(w for x, w in current if x == 1)
    common = {
        "baseline_abstentions": base_ones,
        "baseline_n": base_n,
        "current_abstentions": cur_ones,
        "current_n": cur_n,
        "current_rate": cur_ones / cur_n,
    }
    if base_n < 2:
        return dict(common, status="UNAVAILABLE",
                    reason_codes=["INSUFFICIENT_BASELINE_DATA"],
                    baseline_rate=None, alarm=None)
    p0 = base_ones / base_n
    if p0 <= 0.0 or p0 >= 1.0:
        return dict(common, status="UNAVAILABLE",
                    reason_codes=["BOUNDARY_BASELINE_RATE"],
                    baseline_rate=p0, alarm=None)
    path = betting_log_e_path(p0, current)
    log_e, log_max = path[-1]
    first = None
    for index, (_, run_max) in enumerate(path, start=1):
        if run_max >= log_threshold:
            first = index
            break
    alarm = log_max >= log_threshold
    return dict(
        common,
        status="OK",
        reason_codes=[],
        baseline_rate=p0,
        e_value=_finite_exp(log_e),
        log_e_value=log_e,
        max_e_value=_finite_exp(log_max),
        log_max_e_value=log_max,
        threshold=_finite_exp(log_threshold),
        alpha_rung=alpha_rung,
        first_alarm_step=first,
        alarm=alarm,
        admissible_lambda_min=-1.0 / (1.0 - p0),
        admissible_lambda_max=1.0 / p0,
        kelly_lambda_at_current_rate=_kelly(cur_ones / cur_n, p0),
        steps=len(path),
    )


def _check_text(value, limit, code):
    if (type(value) is not str or not 1 <= len(value) <= limit
            or value != value.strip()
            or any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value)):
        raise ValueError(code)
    for pattern in SECRET_PATTERNS:
        if pattern.search(value):
            raise ValueError("SECRET_PATTERN_REJECTED")


def _base(status, reasons, records, counts):
    return {
        "schema": SCHEMA,
        "status": status,
        "reason_codes": list(reasons),
        "test": TEST_NAME,
        "guarantee": GUARANTEE,
        "input_rung_count": len(records),
        "rung_status_counts": counts,
        "rungs": records,
        "synthetic": True,
        "gpu_job_launched": False,
        "advisory_only": True,
    }


def evaluate(rungs, alpha: float = ALPHA) -> dict:
    """Atomic fail-closed anytime-valid evaluation over ordered windows."""
    if os.environ.get(DISABLE_ENV) == "1":
        raise AnytimeDriftError("MODULE_DISABLED_BY_ENV")
    if type(alpha) is bool or type(alpha) not in (int, float):
        return _reject("ALPHA_INVALID")
    if not math.isfinite(float(alpha)) or not (0.0 < float(alpha) < 1.0):
        return _reject("ALPHA_INVALID")
    alpha = float(alpha)
    if type(rungs) is not list:
        return _reject("INPUT_NOT_LIST")
    if len(rungs) > MAX_RUNGS:
        return _reject("INPUT_TOO_LARGE")
    if not rungs:
        out = _base("UNAVAILABLE_EMPTY", ["EMPTY_INPUT"], [],
                    {"OK": 0, "UNAVAILABLE": 0, "ALARM": 0})
        out["order_pass"] = False
        return out
    try:
        return _evaluate(rungs, alpha)
    except ValueError as exc:
        reason = str(exc)
        if not reason or not reason.isascii():
            reason = "RUNG_INVALID"
        return _reject(reason)


def _reject(reason):
    out = _base("CONFIG_REJECTED", [reason], [],
                {"OK": 0, "UNAVAILABLE": 0, "ALARM": 0})
    out["order_pass"] = False
    return out


def _evaluate(rungs, alpha):
    m = len(rungs)
    alpha_rung = alpha / m
    log_threshold = math.log(m) - math.log(alpha)
    seen = set()
    parsed = []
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
        _check_text(ident, MAX_ID_LEN, "RUNG_ID_INVALID")
        if ident in seen:
            raise ValueError("RUNG_ID_DUPLICATE")
        seen.add(ident)
        reviewer = rung.get("reviewer")
        if reviewer is not None:
            _check_text(reviewer, MAX_REVIEWER_LEN, "REVIEWER_INVALID")
        notes = rung.get("notes")
        if notes is not None:
            if (type(notes) is not str or len(notes) > MAX_NOTES_LEN
                    or any(0xD800 <= ord(ch) <= 0xDFFF for ch in notes)):
                raise ValueError("NOTES_INVALID")
            for pattern in SECRET_PATTERNS:
                if pattern.search(notes):
                    raise ValueError("SECRET_PATTERN_REJECTED")
        baseline = _window(rung["baseline"], "BASELINE")
        current = _window(rung["current"], "CURRENT")
        parsed.append((ident, reviewer, notes, baseline, current))

    records = []
    counts = {"OK": 0, "UNAVAILABLE": 0, "ALARM": 0}
    for ident, reviewer, notes, baseline, current in parsed:
        body = _body(baseline, current, alpha_rung, log_threshold)
        body["alpha"] = alpha
        body["multiplicity_m"] = m
        body["test"] = TEST_NAME
        counts[body["status"]] += 1
        if body["alarm"] is True:
            counts["ALARM"] += 1
        records.append({"rung_id": ident, "reviewer": reviewer,
                        "notes": notes, "verdict": body})
    out = _base("OK", [], records, counts)
    out["alpha"] = alpha
    out["multiplicity_m"] = m
    out["order_pass"] = counts["ALARM"] >= 1 and counts["OK"] == counts["ALARM"]
    out["result_digest"] = hashlib.sha256(_canonical(records).encode("utf-8")).hexdigest()
    return out
