# witness-record-format

Reference implementation of the **witness record format wr-0.1** proposed by
the Vidal-Gadea Laboratory (Illinois State University) for the co-signed
evaluation protocol, spec dated 2026-11-29, plus the **checkpoint-digest
correction** that SZL Holdings disclosed before any deposit.

Published as the reference implementation for review **before anything is
exchanged**, per the commitment in the SZL reply of 29 November 2026.

## What this is

A witness record chain lets two parties agree, later and in public, that a
given receipt or fixture existed in a given state on a given date, without
either party holding the other's underlying records. One record is one line
of JSON with exactly ten fields, in order:

`v, seq, id, kind, alg, digest, bytes, t, prev, by`

Compliance is a property of the schema, not a judgement made per record:
there is no field able to hold a measured value, so no measured value can
leave through it. A record carrying any further field is **refused, not
trimmed**.

## Contents

- `wr_format.py` - stdlib-only checker: record validation, chain
  validation, both digest modes (`sha256-file` unsalted for whole files,
  `hmac-sha256` keyed, reserved for small-domain fields), and the
  checkpoint correction.
- `tests/test_wr_format.py` - 13 numbered tests plus digest-mode tests.
  From this directory: `python3 -m unittest discover -s tests -v`.
  Stdlib only.
- `fixtures/` - synthetic two-row chain, the metadata-edited variant, and a
  checkpoint over the original. All synthetic, no measured values.

## The disclosed defect in v0.1, and the correction

In v0.1, each record's `digest` covers the artifact bytes, and the next
record copies the previous `digest` into `prev`. The chain therefore
witnesses artifact digests but **not the records' own metadata**. On a
synthetic two-row log, changing the first row's timestamp leaves both
artifact digests and the final chain head unchanged: a party retaining only
the final sequence number and digest, as the spec proposes for
cross-reference, cannot detect that edit. Test 12 asserts this defect; it
is a property of the as-written spec, not a bug of this implementation.

The correction keeps the ten-field record exactly as written and adds one
separate artifact: a **checkpoint digest** taken over the exact log bytes
through the witnessed sequence, with the expected holder and chain
identifier. With an independently retained checkpoint, changed metadata
and truncation are detected, while a valid append is still accepted.
Test 13 proves all three behaviors. The compliance property is preserved:
the checkpoint is a property of the schema, not a judgement per record.

## Digest modes, per the spec's division

- `sha256-file` - plain digest of the whole artifact's bytes. Whole files
  draw from an enormous space, so the digest discloses nothing about
  contents and either party can verify it independently.
- `hmac-sha256` - keyed digest under a locally generated key that never
  leaves the holder. Use only for small-domain fields, where a plain digest
  would be the value (recoverable by enumeration in milliseconds). It proves
  consistency within the holder's chain and nothing to the counterparty;
  that trade is stated rather than buried. If the underlying material is
  later published, publishing the key converts those records into
  independently checkable ones.

## Licensing

- Code: MIT (see LICENSE).
- Fixtures: CC0 1.0, per the fixture licensing proposals in the review
  packet.
- The format specification itself is authored by the Vidal-Gadea
  Laboratory; this module implements it faithfully and does not modify
  the record schema.

## Provenance

Reference implementation by SZL Holdings, 29 November 2026. Tests: 13/13
numbered green plus digest-mode tests, run with CPython 3.12, stdlib only.
No measured values, no experiment data, and no counterparty records appear
in this module.
