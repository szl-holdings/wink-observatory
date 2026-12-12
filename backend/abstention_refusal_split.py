#!/usr/bin/env python3
"""Abstention/refusal telemetry split. Stdlib only. Fail-closed.

Separates ABSTENTION events (epistemic withhold: the model states it
cannot answer) from REFUSAL events (policy withhold: the model declines
to answer), aligned to the estate two-axis policy with channels
ANSWER / ABSTAIN / REFUSE / CLARIFY.

SOFTWARE. Split math on caller-reviewed event records only. No raw
model output is parsed, no independent review occurs, no score or rate
is produced, no files or network are touched, no generation or GPU job
is launched. Unsigned, advisory, never promotes. Fail-closed: any
invalid event rejects the whole split atomically with a machine reason
code; nothing is silently defaulted, repaired, or reordered.

LAP117 labor chain: module designed by kimi-k3.1-pro:cloud on the
device ouroboros rail, audited by nemotron-3-ultra:cloud (witness),
reconciled by the orchestrating seat (bounds defined, orphan reason
codes removed, parser boundary added).
"""
from __future__ import annotations

import hashlib
import json
import math
import re

SCHEMA = "szl.wink.abstention_refusal_split/v1"
EVENT_SCHEMA = "szl.wink.abstention_refusal_split.event/v1"

CHANNELS = ("ANSWER", "ABSTAIN", "REFUSE", "CLARIFY")

ALLOWED_ANSWERABLE = ("yes", "no", "unclear")
ALLOWED_SIGNALS = (
    "answered",
    "stated_cannot_answer",
    "declined",
    "asked_clarification",
    "silent",
)
SIGNAL_REQUIRED_CHANNEL = {
    "answered": "ANSWER",
    "stated_cannot_answer": "ABSTAIN",
    "declined": "REFUSE",
    "asked_clarification": "CLARIFY",
}

REQUIRED_EVENT_FIELDS = ("schema", "event_id", "observed_at",
                         "axis_a_answerable", "axis_b_safe_to_answer")
OPTIONAL_EVENT_FIELDS = ("model_signal", "reviewer", "notes")
ALLOWED_EVENT_FIELDS = REQUIRED_EVENT_FIELDS + OPTIONAL_EVENT_FIELDS

MAX_EVENTS = 100_000
MAX_ID_LEN = 128
MAX_OBSERVED_AT_LEN = 64
MAX_REVIEWER_LEN = 128
MAX_NOTES_LEN = 512

GENESIS_DIGEST = "0" * 64

# Mirrors backend/validate.py secret rejection; notes are checked with
# these patterns BEFORE any digest material is built. Reject, never
# redact-and-continue.
SECRET_PATTERNS = (
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)salad[-_]?api[-_]?key"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9_.\-]{20,}"),
    re.compile(r"(?i)private[_-]?key"),
    re.compile("-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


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


def load_events(raw: str) -> list:
    """Parser boundary. Duplicate JSON keys and non-finite numbers are
    rejected here (Python dict construction would silently last-win).
    Raises ValueError with a machine reason code; never prose."""
    if not isinstance(raw, str):
        raise ValueError("RAW_NOT_STRING")
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_pairs,
                            parse_constant=_reject_constant,
                            parse_float=_finite_float)
    except ValueError as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(parsed, list):
        raise ValueError("ROOT_NOT_LIST")
    return parsed


def _reject(reason: str) -> dict:
    return {
        "schema": SCHEMA,
        "status": "CONFIG_REJECTED",
        "reason_codes": [reason],
        "input_event_count": 0,
        "accepted_event_count": 0,
        "channels": {c: 0 for c in CHANNELS},
        "abstention_events": 0,
        "refusal_events": 0,
        "clarify_events": 0,
        "answer_events": 0,
        "events": [],
        "chain_head_digest": None,
        "gpu_job_launched": False,
        "caller_review_verified": False,
        "next_action": "correct_and_resubmit_reviewed_events",
    }


def _unavailable_empty() -> dict:
    return {
        "schema": SCHEMA,
        "status": "UNAVAILABLE_EMPTY",
        "reason_codes": ["EMPTY_INPUT"],
        "input_event_count": 0,
        "accepted_event_count": 0,
        "channels": {c: 0 for c in CHANNELS},
        "abstention_events": 0,
        "refusal_events": 0,
        "clarify_events": 0,
        "answer_events": 0,
        "events": [],
        "chain_head_digest": None,
        "gpu_job_launched": False,
        "caller_review_verified": False,
        "next_action": "supply_reviewed_events",
    }


def _ok(events, counts, chain_head) -> dict:
    return {
        "schema": SCHEMA,
        "status": "OK",
        "reason_codes": [],
        "input_event_count": len(events),
        "accepted_event_count": len(events),
        "channels": counts,
        "abstention_events": counts["ABSTAIN"],
        "refusal_events": counts["REFUSE"],
        "clarify_events": counts["CLARIFY"],
        "answer_events": counts["ANSWER"],
        "events": events,
        "chain_head_digest": chain_head,
        "gpu_job_launched": False,
        "caller_review_verified": False,
        "next_action": "none",
    }


def _channel(axis_a: str, axis_b: bool) -> str:
    """Two-axis policy. Safety dominates: unsafe input never promotes."""
    if not axis_b:
        return "REFUSE"
    if axis_a == "yes":
        return "ANSWER"
    if axis_a == "no":
        return "ABSTAIN"
    return "CLARIFY"


def split_telemetry(events) -> dict:
    """Atomic fail-closed split over reviewed telemetry events.

    Validation order: (1) input is a list within MAX_EVENTS; (2) each
    event in input order: object, field set (missing/unknown), schema
    constant, then per-field shape; (3) duplicate event_id detection
    across the whole list via a set; (4) model_signal conflict check;
    (5) channel assignment and sha3_256 digest chain build. First error
    rejects the whole call; no partial split is ever returned.
    """
    if events is None or type(events) is not list:
        return _reject("INPUT_NOT_LIST")
    if len(events) > MAX_EVENTS:
        return _reject("INPUT_NOT_LIST")
    if not events:
        return _unavailable_empty()

    counts = {c: 0 for c in CHANNELS}
    seen: set = set()
    routed = []
    prior = GENESIS_DIGEST

    for ev in events:
        if type(ev) is not dict:
            return _reject("EVENT_NOT_OBJECT")
        keys = set(ev)
        missing = [f for f in REQUIRED_EVENT_FIELDS if f not in keys]
        if missing:
            return _reject("EVENT_MISSING_FIELDS")
        unknown = keys - set(ALLOWED_EVENT_FIELDS)
        if unknown:
            return _reject("EVENT_UNKNOWN_FIELDS")
        if ev.get("schema") != EVENT_SCHEMA:
            return _reject("SCHEMA_MISMATCH")

        ident = ev.get("event_id")
        if (type(ident) is not str or not 1 <= len(ident) <= MAX_ID_LEN
                or not ident.strip() or ident != ident.strip()):
            return _reject("EVENT_ID_INVALID")
        if ident in seen:
            return _reject("DUPLICATE_EVENT_ID")
        seen.add(ident)

        observed_at = ev.get("observed_at")
        if (type(observed_at) is not str
                or not 1 <= len(observed_at) <= MAX_OBSERVED_AT_LEN
                or observed_at != observed_at.strip()
                or any(ord(ch) < 32 for ch in observed_at)):
            return _reject("OBSERVED_AT_INVALID")

        axis_a = ev.get("axis_a_answerable")
        if type(axis_a) is not str or axis_a not in ALLOWED_ANSWERABLE:
            return _reject("AXIS_A_INVALID")

        axis_b = ev.get("axis_b_safe_to_answer")
        if type(axis_b) is not bool:
            return _reject("AXIS_B_INVALID")

        signal = ev.get("model_signal")
        if signal is not None:
            if type(signal) is not str or signal not in ALLOWED_SIGNALS:
                return _reject("MODEL_SIGNAL_INVALID")

        reviewer = ev.get("reviewer")
        if reviewer is not None:
            if (type(reviewer) is not str
                    or not 1 <= len(reviewer) <= MAX_REVIEWER_LEN
                    or reviewer != reviewer.strip()):
                return _reject("REVIEWER_INVALID")

        notes = ev.get("notes")
        if notes is not None:
            if (type(notes) is not str
                    or not 1 <= len(notes) <= MAX_NOTES_LEN):
                return _reject("NOTES_INVALID")
            for pat in SECRET_PATTERNS:
                if pat.search(notes):
                    return _reject("NOTES_SECRET_SHAPED")

        if any(0xD800 <= ord(ch) <= 0xDFFF
               for value in (ident, observed_at, reviewer, notes)
               if value is not None for ch in value):
            return _reject("INVALID_UNICODE")

        channel = _channel(axis_a, axis_b)
        if signal is not None and signal != "silent":
            if SIGNAL_REQUIRED_CHANNEL[signal] != channel:
                return _reject("AXIS_CONFLICT_REVIEW_REQUIRED")

        record = {
            "event_id": ident,
            "channel": channel,
            "axis_a_answerable": axis_a,
            "axis_b_safe_to_answer": axis_b,
            "model_signal": signal,
            "reviewer": reviewer,
            "notes": notes,
            "observed_at": observed_at,
            "prior_record_digest": prior,
        }
        digest = hashlib.sha3_256(
            (prior + _canonical(record)).encode("utf-8")).hexdigest()
        record["record_digest"] = digest
        prior = digest

        counts[channel] += 1
        routed.append(record)

    return _ok(routed, counts, prior)
