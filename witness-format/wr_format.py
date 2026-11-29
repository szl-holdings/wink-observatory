"""Witness record format wr-0.1 - reference checker with checkpoint correction.

Reference implementation of the witness record format v0.1 proposed by the
Vidal-Gadea Laboratory (spec dated 2026-11-29), plus the checkpoint-digest
correction disclosed by SZL Holdings before any deposit.

Design rule of the format: compliance is a property of the schema, not a
judgement made per record. There is no field able to hold a measured value.

Stdlib only. Python 3.8+.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re

__all__ = [
    "FORMAT_VERSION", "FIELDS", "KINDS", "ALGS",
    "ValidationError", "validate_record", "validate_chain",
    "sha256_file_digest", "hmac_sha256_digest", "verify_artifact",
    "make_checkpoint", "verify_against_checkpoint", "load_jsonl",
]

FORMAT_VERSION = "wr-0.1"

# Field order is normative. A record carrying any further field is refused
# rather than trimmed.
FIELDS = ["v", "seq", "id", "kind", "alg", "digest", "bytes", "t", "prev", "by"]
KINDS = ("receipt", "fixture", "table", "script", "output")
ALGS = ("sha256-file", "hmac-sha256")

_HEX64 = re.compile(r"^[0-9a-f]{64}\Z")
_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


class ValidationError(Exception):
    """Machine-readable refusal. The checker never trims or repairs."""


def _refuse(code: str, detail: str = "") -> None:
    raise ValidationError(code if not detail else code + ": " + detail)


def validate_record(record) -> None:
    """Validate one record against the wr-0.1 schema. Refuses, never trims."""
    if not isinstance(record, dict):
        _refuse("NOT_AN_OBJECT")
    if list(record.keys()) != FIELDS:
        _refuse("FIELD_SET_OR_ORDER_INVALID", str(list(record.keys())))
    if record["v"] != FORMAT_VERSION:
        _refuse("VERSION_INVALID", str(record["v"]))
    if not isinstance(record["seq"], int) or isinstance(record["seq"], bool) or record["seq"] < 1:
        _refuse("SEQ_INVALID")
    if not isinstance(record["id"], str) or not 1 <= len(record["id"]) <= 64:
        _refuse("ID_INVALID")
    if record["kind"] not in KINDS:
        _refuse("KIND_INVALID", str(record["kind"]))
    if record["alg"] not in ALGS:
        _refuse("ALG_INVALID", str(record["alg"]))
    if not isinstance(record["digest"], str) or not _HEX64.match(record["digest"]):
        _refuse("DIGEST_INVALID")
    if not isinstance(record["bytes"], int) or isinstance(record["bytes"], bool) or record["bytes"] < 1:
        _refuse("BYTES_INVALID")
    if not isinstance(record["t"], str) or not _TIME.match(record["t"]):
        _refuse("TIME_NOT_RFC3339_Z")
    if record["seq"] == 1:
        if record["prev"] is not None:
            _refuse("PREV_MUST_BE_NULL_AT_SEQ_1")
    elif not isinstance(record["prev"], str) or not _HEX64.match(record["prev"]):
        _refuse("PREV_INVALID")
    if not isinstance(record["by"], str) or not 1 <= len(record["by"]) <= 32:
        _refuse("HOLDER_INVALID")


def validate_chain(records) -> None:
    """Validate a full chain: seq starts at 1, increments by 1, prev links.

    v0.1 semantics, as written in the spec: prev carries the digest field of
    the record at seq minus 1. NOTE (disclosed defect, see README): this
    commits the chain to the artifact digests, NOT to the records' own
    metadata. Metadata edits in an early record leave every later digest and
    the chain head unchanged. The checkpoint correction closes exactly this
    hole and is implemented below as a separate artifact.
    """
    if not isinstance(records, list) or not records:
        _refuse("CHAIN_EMPTY_OR_NOT_LIST")
    for i, record in enumerate(records):
        try:
            validate_record(record)
        except ValidationError as e:
            _refuse("RECORD_INVALID", "seq_index=%d %s" % (i + 1, e))
        if record["seq"] != i + 1:
            _refuse("SEQ_NOT_MONOTONIC_FROM_1", "expected %d got %d" % (i + 1, record["seq"]))
        if i > 0 and record["prev"] != records[i - 1]["digest"]:
            _refuse("PREV_LINK_BROKEN", "at seq %d" % record["seq"])


# --- artifact digests -----------------------------------------------------


def sha256_file_digest(data: bytes) -> str:
    """Plain digest of whole artifact bytes. Use unsalted for whole files."""
    if not isinstance(data, (bytes, bytearray)):
        _refuse("ARTIFACT_NOT_BYTES")
    return hashlib.sha256(bytes(data)).hexdigest()


def hmac_sha256_digest(data: bytes, key: bytes) -> str:
    """Keyed digest. Reserve for small-domain fields; key never leaves the holder."""
    if not isinstance(key, (bytes, bytearray)) or not key:
        _refuse("HMAC_KEY_INVALID")
    return hmac.new(bytes(key), bytes(data), hashlib.sha256).hexdigest()


def verify_artifact(record: dict, data: bytes, key: bytes = None) -> bool:
    """Verify a record's digest against artifact bytes, mode per record['alg'].

    sha256-file: independently verifiable by anyone holding the file.
    hmac-sha256: verifies consistency within the holder's own chain only;
    it proves nothing to the other party without the key (stated, not buried).
    """
    if record["alg"] == "sha256-file":
        return hmac.compare_digest(record["digest"], sha256_file_digest(data))
    if record["alg"] == "hmac-sha256":
        if key is None:
            _refuse("HMAC_KEY_REQUIRED")
        return hmac.compare_digest(record["digest"], hmac_sha256_digest(data, key))
    _refuse("ALG_INVALID")


# --- checkpoint correction (SZL, disclosed before deposit) ----------------


def _checkpoint_envelope(holder: str, chain_id: str, seq: int, log_sha256: str) -> bytes:
    return json.dumps(
        {"chain_id": chain_id, "holder": holder, "log_sha256": log_sha256, "seq": seq},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")


def make_checkpoint(log_bytes: bytes, seq: int, holder: str, chain_id: str) -> dict:
    """Checkpoint over the exact log bytes through the witnessed sequence.

    Separate artifact; the ten-field record schema is untouched. If the log
    is a JSONL file, log_bytes must be the exact file bytes through the end
    of record `seq` (including the trailing newline of that record).
    """
    if not isinstance(log_bytes, (bytes, bytearray)) or not log_bytes:
        _refuse("LOG_BYTES_INVALID")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        _refuse("CHECKPOINT_SEQ_INVALID")
    if not isinstance(holder, str) or not holder or not isinstance(chain_id, str) or not chain_id:
        _refuse("CHECKPOINT_IDENTITY_INVALID")
    log_sha = hashlib.sha256(bytes(log_bytes)).hexdigest()
    return {
        "holder": holder,
        "chain_id": chain_id,
        "seq": seq,
        "log_sha256": log_sha,
        "checkpoint_sha256": hashlib.sha256(
            _checkpoint_envelope(holder, chain_id, seq, log_sha)).hexdigest(),
    }


def verify_against_checkpoint(log_bytes: bytes, checkpoint: dict,
                             expected_holder: str, expected_chain_id: str) -> None:
    """Verify current log bytes against an independently retained checkpoint.

    Refuses when: the checkpoint identity differs (wrong holder/chain), the
    checkpoint envelope was altered, metadata inside the witnessed prefix
    changed, or the log was truncated below the witnessed sequence. A valid
    append after the checkpoint sequence is accepted.
    """
    if not isinstance(checkpoint, dict) or set(checkpoint.keys()) != {
            "holder", "chain_id", "seq", "log_sha256", "checkpoint_sha256"}:
        _refuse("CHECKPOINT_SCHEMA_INVALID")
    if checkpoint["holder"] != expected_holder or checkpoint["chain_id"] != expected_chain_id:
        _refuse("CHECKPOINT_IDENTITY_MISMATCH")
    recomputed = hashlib.sha256(_checkpoint_envelope(
        checkpoint["holder"], checkpoint["chain_id"], checkpoint["seq"],
        checkpoint["log_sha256"])).hexdigest()
    if recomputed != checkpoint["checkpoint_sha256"]:
        _refuse("CHECKPOINT_ENVELOPE_ALTERED")
    prefix = _prefix_through_seq(log_bytes, checkpoint["seq"])
    if prefix is None:
        _refuse("LOG_TRUNCATED_BELOW_CHECKPOINT")
    if hashlib.sha256(prefix).hexdigest() != checkpoint["log_sha256"]:
        _refuse("WITNESSED_PREFIX_CHANGED")


def _prefix_through_seq(log_bytes: bytes, seq: int):
    """Exact bytes through the end of the seq-th JSONL record, or None."""
    lines = bytes(log_bytes).split(b"\n")
    # A trailing newline yields one empty tail element; count real records.
    records = [ln for ln in lines if ln.strip()]
    if len(records) < seq:
        return None
    consumed = 0
    kept = []
    for ln in lines:
        if consumed == seq:
            break
        kept.append(ln)
        if ln.strip():
            consumed += 1
    # kept ends right after the newline of record seq (or at EOF)
    return b"\n".join(kept) + (b"\n" if len(kept) < len(lines) else b"")


def load_jsonl(text: str):
    """Parse a JSONL witness log; each line must be a JSON object."""
    records = []
    for line in text.splitlines():
        if not line.strip():
            continue
        records.append(json.loads(line))
    return records
