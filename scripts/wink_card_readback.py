#!/usr/bin/env python3
"""Check two public WINK cards against reviewed source language at immutable revisions."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import re
import sys
from urllib.request import urlopen

ORG = "SZLHOLDINGS"
TARGETS = {"space": ("spaces", "wink-observatory"), "dataset": ("datasets", "wink-observatory-data")}
SHA = re.compile(r"[a-f0-9]{40}\Z")
SOURCE_REVIEW = ("https://github.com/szl-holdings/wink-observatory/blob/"
                 "ad4ac29b6db0dc27faac7b5cdd617f8457c32141/docs/A10_SUPERSESSION_20261117.md")
REVIEWED = {
    "space": {
        "draft_protocol": "A 3D evidence display for the proposed **SZL Holdings × Vidal-Gadea Lab** evaluation protocol (v1.1, not frozen).",
        "a10_interpretation": "The legacy summaries cannot separate these effects.",
        "scorer_semantics": "the archived scorer combines answer extraction and correctness.",
    },
    "dataset": {
        "draft_protocol": "proposed SZL × Vidal-Gadea Lab evaluation protocol (v1.1, not frozen).",
        "a10_interpretation": "The preservation verdict remains **UNINTERPRETABLE**.",
        "scorer_semantics": "extracts the first standalone A–D answer and checks it against the answer key.",
    },
}
SUPERSEDED = {
    "space": ("A live 3D instrument for the co-signed", "measures letter-format compliance, not correctness"),
    "dataset": ("co-signed SZL × Vidal-Gadea Lab evaluation protocol", "letter-format compliance, not correctness"),
}

def card_findings(kind: str, raw: bytes) -> list[str]:
    card = raw.decode("utf-8-sig").replace("\r\n", "\n")
    # Ignore card metadata when assessing what the explanatory prose says.
    if card.startswith("---\n"):
        _, separator, card = card[4:].partition("\n---\n")
        if not separator:
            return ["unclosed_front_matter"]
    prose = " ".join(card.split())
    missing = [f"missing_{label}" for label, phrase in REVIEWED[kind].items() if phrase not in prose]
    if SOURCE_REVIEW not in prose:
        missing.append("missing_source_review")
    if any(phrase in prose for phrase in SUPERSEDED[kind]):
        missing.append("superseded_wording_present")
    return missing

def fetch(url: str) -> bytes:
    limit = 2 * 1024 * 1024
    with urlopen(url, timeout=15) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("response_size")
    return data

def observe(kind: str, revision: str | None, read=fetch) -> dict:
    namespace, name = TARGETS[kind]
    repo = f"{ORG}/{name}"
    result = {"kind": kind, "repository": repo, "revision": revision, "state": "UNAVAILABLE"}
    try:
        if revision is not None and not SHA.fullmatch(revision):
            raise ValueError("revision_must_be_a_full_sha")
        meta = f"https://huggingface.co/api/{namespace}/{repo}"
        info = json.loads(read(meta if revision is None else f"{meta}/revision/{revision}"))
        actual = info["sha"]
        if info.get("id") != repo or info.get("private") is not False or not isinstance(actual, str) or not SHA.fullmatch(actual) or (revision is not None and actual != revision):
            raise ValueError("public_revision_unverified")
        url = f"https://huggingface.co/{namespace}/{repo}/raw/{actual}/README.md"
        result.update(revision=actual, url=url)
        raw = read(url)
        findings = card_findings(kind, raw)
        result.update(sha256=hashlib.sha256(raw).hexdigest(), findings=findings,
                      state="DRIFT" if findings else "MATCHED_REVIEWED_WORDING")
    except (KeyError, TypeError, OSError, ValueError) as exc:
        result["error"] = type(exc).__name__
    return result

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--space-revision", help="Full Hub commit; defaults to the current public head")
    parser.add_argument("--dataset-revision", help="Full Hub commit; defaults to the current public head")
    args = parser.parse_args()
    rows = [observe("space", args.space_revision), observe("dataset", args.dataset_revision)]
    print(json.dumps({"checked_at": datetime.now(timezone.utc).isoformat(), "cards": rows}, indent=2))
    return 0 if all(row["state"] == "MATCHED_REVIEWED_WORDING" for row in rows) else 1

if __name__ == "__main__":
    sys.exit(main())
