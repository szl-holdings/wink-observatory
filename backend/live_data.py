"""Revision-pinned, bounded public scientific data readback. No secrets or lab PII.

Reading a public repository is not reading a live experiment. The release
controller must separately verify Space runtime identity and witness authority.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import http.client
import io
import json
import math
from pathlib import Path
import re
import socket
import ssl
from threading import Event, Lock, Thread
import time
from urllib.parse import urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DATASET = "SZLHOLDINGS/wink-observatory-data"
FILES = {"fleet": "fleet/snapshot.json", "protocol": "protocol/status.json",
         "witness": "witness/records.json", "heldout": "receipts/v5-heldout.json",
         "bench": "receipts/v5-bench.json", "diagnosis": "receipts/a10-diagnosis.json"}
SHA = re.compile(r"[a-f0-9]{40}\Z")
MAX_BYTES = 262144
TTL = 60.0
REFRESH_BUDGET = 5.5  # Browser aborts at 7.5 seconds.
_lock = Lock()
_cache: dict = {}
_flight = None

class SourceUnavailable(ValueError):
    """Inadequate source evidence, not an empty observation."""

def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise SourceUnavailable("SOURCE_DEADLINE")
    return seconds


class DeadlineReader(io.RawIOBase):
    """Re-arm every socket receive against the original absolute deadline."""
    def __init__(self, sock, deadline):
        super().__init__()
        self.sock, self.deadline = sock, deadline
        self.received = 0

    def readable(self):
        return True

    def readinto(self, buffer):
        self.sock.settimeout(remaining(self.deadline))
        count = self.sock.recv_into(buffer)
        remaining(self.deadline)
        self.received += count
        if self.received > 2 * MAX_BYTES + 65536:
            raise SourceUnavailable("SOURCE_WIRE_BYTE_BUDGET")
        return count


class ResponseSocket:
    def __init__(self, sock, deadline):
        self.sock, self.deadline = sock, deadline

    def makefile(self, mode):
        if mode != "rb":
            raise SourceUnavailable("UNEXPECTED_HTTP")
        return io.BufferedReader(DeadlineReader(self.sock, self.deadline))


def connect_tls(host, deadline):
    # Resolve only the fixed allowlisted host. The single refresh worker may
    # be blocked by OS DNS; waiting dashboard routes still have a hard budget,
    # and no replacement worker is launched until it actually exits.
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    raw = None
    for family, kind, proto, _, address in addresses:
        candidate = socket.socket(family, kind, proto)
        try:
            candidate.settimeout(remaining(deadline))
            candidate.connect(address)
        except OSError:
            candidate.close()
            continue
        except BaseException:
            candidate.close()
            raise
        raw = candidate
        break
    if raw is None:
        raise SourceUnavailable("PUBLIC_SOURCE_UNAVAILABLE")
    try:
        raw.settimeout(remaining(deadline))
        context = ssl.create_default_context()
        raw.settimeout(remaining(deadline))
        return context.wrap_socket(raw, server_hostname=host)
    except BaseException:
        raw.close()
        raise


def pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise SourceUnavailable("DUPLICATE_JSON_KEY")
        out[key] = value
    return out

def nonfinite(_):
    raise SourceUnavailable("NONFINITE_NUMBER")

def finite_float(value: str) -> float:
    number=float(value)
    if not math.isfinite(number):
        raise SourceUnavailable("NONFINITE_NUMBER")
    return number

def get_json(url: str, *, deadline=None) -> dict:
    if deadline is None:
        deadline = time.monotonic() + REFRESH_BUDGET
    p = urlsplit(url)
    allowed = (
        (p.netloc == "huggingface.co" and not p.query and
         (p.path == "/api/datasets/" + DATASET or
          p.path == "/api/spaces/SZLHOLDINGS/wink-observatory" or
          p.path.startswith("/datasets/" + DATASET + "/raw/")))
        or (p.netloc == "www.ebi.ac.uk" and
            p.path == "/europepmc/webservices/rest/search")
    )
    if p.scheme != "https" or p.username or p.password or p.fragment or not allowed:
        raise SourceUnavailable("SOURCE_URL_NOT_ALLOWLISTED")
    target = p.path + ("?" + p.query if p.query else "")
    if any(ord(c) <= 32 or ord(c) >= 127 for c in target):
        raise SourceUnavailable("SOURCE_URL_NOT_ALLOWLISTED")
    try:
        # No proxy, redirects or unverified TLS; bounded HTTP framing.
        with connect_tls(p.netloc, deadline) as sock:
            sock.settimeout(remaining(deadline))
            sock.sendall((f"GET {target} HTTP/1.1\r\nHost: {p.netloc}\r\n"
                          "Accept: application/json\r\nUser-Agent: SZL-WINK-Observatory/1\r\n"
                          "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode("ascii"))
            with http.client.HTTPResponse(ResponseSocket(sock, deadline), method="GET") as response:
                response.begin()
                if response.status != 200:
                    raise SourceUnavailable("UNEXPECTED_HTTP")
                raw = response.read(MAX_BYTES + 1)
                if len(raw) <= MAX_BYTES and response.length not in (None, 0):
                    raise SourceUnavailable("PUBLIC_SOURCE_UNAVAILABLE")
    except (OSError, http.client.HTTPException) as exc:
        raise SourceUnavailable("PUBLIC_SOURCE_UNAVAILABLE") from exc
    remaining(deadline)
    if not raw or len(raw) > MAX_BYTES:
        raise SourceUnavailable("SOURCE_BYTE_BUDGET")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=nonfinite, parse_float=finite_float)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise SourceUnavailable("SOURCE_INVALID_JSON") from exc
    if not isinstance(value, dict):
        raise SourceUnavailable("SOURCE_NOT_OBJECT")
    remaining(deadline)
    return value

def utc(value: str) -> datetime:
    if not isinstance(value, str) or len(value) > 42:
        raise SourceUnavailable("SOURCE_TIMESTAMP_INVALID")
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SourceUnavailable("SOURCE_TIMESTAMP_INVALID") from exc
    if d.tzinfo is None or d.utcoffset().total_seconds() != 0:
        raise SourceUnavailable("SOURCE_TIMESTAMP_NOT_UTC")
    return d

def validate(docs: dict) -> None:
    schemas = {"fleet": "wink/fleet-snapshot/v0.1",
               "protocol": "wink/protocol-status/v0.1",
               "witness": "wink/witness/v0.1-draft",
               "heldout": "wink/receipt-heldout/v0.1",
               "bench": "wink/receipt-bench/v0.1"}
    for key, schema in schemas.items():
        if docs.get(key, {}).get("schema_version") != schema:
            raise SourceUnavailable("SOURCE_SCHEMA_MISMATCH_" + key)
    fleet = docs["fleet"]
    groups, totals = fleet.get("groups"), fleet.get("totals")
    if not isinstance(groups, list) or not isinstance(totals, dict) or len(groups) > 250:
        raise SourceUnavailable("FLEET_INCOMPLETE")
    if any(not isinstance(row, dict) or row.get("status") not in
           {"running", "parked", "complete", "degraded", "stopped", "not-found"}
           for row in groups):
        raise SourceUnavailable("FLEET_STATUS_INVALID")
    n, itemized, active = (totals.get(k) for k in ("groups", "itemized_here", "active"))
    if (any(type(v) is not int or v < 0 for v in (n, itemized, active))
            or itemized != len(groups) or itemized > n or active > n):
        raise SourceUnavailable("FLEET_TOTALS_CONTRADICT")
    utc(fleet.get("captured_at"))
    records = docs["witness"].get("records")
    if not isinstance(records, list) or len(records) > 5000:
        raise SourceUnavailable("WITNESS_INCOMPLETE")
    prev = None
    for i, row in enumerate(records):
        if not isinstance(row, dict) or row.get("sequence") != i or row.get("prev_digest") != prev:
            raise SourceUnavailable("WITNESS_CHAIN_IDENTITY_MISMATCH")
        utc(row.get("recorded_at"))
        body = {k: v for k, v in row.items() if k != "digest"}
        raw = json.dumps(body, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode()
        digest = hashlib.sha3_256(raw).hexdigest()
        if row.get("digest") != digest:
            raise SourceUnavailable("WITNESS_DIGEST_MISMATCH")
        prev = digest
    freeze = docs["protocol"].get("freeze")
    if not isinstance(freeze, dict) or type(freeze.get("frozen")) is not bool:
        raise SourceUnavailable("PROTOCOL_FREEZE_UNKNOWN")
    if freeze["frozen"] and not freeze.get("freeze_date"):
        raise SourceUnavailable("UNSUPPORTED_FROZEN_CLAIM")
    criteria = docs["heldout"].get("criteria")
    if not isinstance(criteria, list) or not criteria:
        raise SourceUnavailable("HELDOUT_EVIDENCE_MISSING")
    if any(not isinstance(c, dict) or not isinstance(c.get("trippability_audit"), dict)
           for c in criteria):
        raise SourceUnavailable("A9_TRIPPABILITY_EVIDENCE_MISSING")

def fetch_public(*, deadline=None) -> dict:
    if deadline is None:
        deadline = time.monotonic() + REFRESH_BUDGET
    info = get_json("https://huggingface.co/api/datasets/" + DATASET, deadline=deadline)
    sha = info.get("sha")
    if (info.get("id") != DATASET or info.get("private") is not False
            or not isinstance(sha, str) or not SHA.fullmatch(sha)):
        raise SourceUnavailable("DATASET_REVISION_UNAVAILABLE")
    docs = {key: get_json(f"https://huggingface.co/datasets/{DATASET}/raw/{sha}/{path}", deadline=deadline)
            for key, path in FILES.items()}
    validate(docs)
    remaining(deadline)
    return {"source_state": "PUBLIC_DATASET_READBACK", "source_kind": "PUBLIC_REPOSITORY",
            "dataset_revision": sha, "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "signature_verified": False, "independent_lab_verified": False,
            "wetlab_instrument_state": "NOT_CONNECTED", "docs": docs}

def mirror() -> dict:
    docs = {}
    for key, path in FILES.items():
        file = ROOT / "data" / path
        if not file.is_file() or file.stat().st_size > MAX_BYTES:
            raise SourceUnavailable("PACKAGED_MIRROR_MISSING")
        docs[key] = json.loads(file.read_text(encoding="utf-8"),
                               object_pairs_hook=pairs, parse_constant=nonfinite,
                               parse_float=finite_float)
    validate(docs)
    return {"source_state": "OFFLINE_PACKAGED_MIRROR", "source_kind": "PACKAGED_REPOSITORY",
            "dataset_revision": None, "retrieved_at": None,
            "signature_verified": False, "independent_lab_verified": False,
            "wetlab_instrument_state": "NOT_CONNECTED", "docs": docs}

def unavailable():
    return {"source_state": "UNAVAILABLE", "source_kind": "UNKNOWN",
            "dataset_revision": None, "retrieved_at": None,
            "signature_verified": False, "independent_lab_verified": False,
            "wetlab_instrument_state": "NOT_CONNECTED", "docs": {}}


class Flight:
    def __init__(self, deadline):
        self.deadline = deadline
        self.done = Event()
        self.result = None


def refresh(flight):
    global _flight
    try:
        result = fetch_public(deadline=flight.deadline)
        # Publish the entirely validated bundle as one revision, never mutate
        # the cached object. Copy/serialization belong to readers outside lock.
        with _lock:
            completed = time.monotonic()
            if completed >= flight.deadline:
                raise SourceUnavailable("SOURCE_DEADLINE")
            _cache.update(time=completed, ok=result)
            flight.result = result
    except Exception:
        # Failure (including unexpected malformed source) never replaces OK.
        # Cold mirror keeps compatibility, but may not delay a waiting reader.
        try:
            with _lock:
                has_success = bool(_cache.get("ok"))
            flight.result = (mirror() if not has_success and time.monotonic() < flight.deadline
                             else unavailable())
        except Exception:
            flight.result = unavailable()
    finally:
        with _lock:
            _flight = None
            flight.done.set()


def cached_result(record, state):
    result = copy.deepcopy(record["ok"])
    result["source_state"] = state
    result["cache_age_seconds"] = round(time.monotonic() - record["time"], 1)
    return result


def snapshot(*, force: bool = False) -> dict:
    global _flight
    deadline = time.monotonic() + REFRESH_BUDGET
    start_failed = False
    with _lock:
        record = _cache.copy()
        if not force and record.get("ok") and time.monotonic() - record["time"] < TTL:
            flight = None
        else:
            if _flight is None:
                _flight = Flight(deadline)
                try:
                    Thread(target=refresh, args=(_flight,), daemon=True).start()
                except RuntimeError:
                    _flight = None
            flight = _flight
            start_failed = flight is None
    if start_failed:
        return (cached_result(record, "STALE_LAST_SUCCESS") if record.get("ok")
                else unavailable())
    if flight is None:
        return (cached_result(record, "RECENT_READBACK_CACHE") if record.get("ok")
                else unavailable())
    # Both cold concurrent routes join one refresh, with their own deadline
    # capped by that flight. A stuck resolver cannot spawn another worker.
    flight.done.wait(max(0.0, min(deadline, flight.deadline) - time.monotonic()))
    if flight.done.is_set() and flight.result is not None:
        result = flight.result
        if result["source_state"] == "PUBLIC_DATASET_READBACK":
            return copy.deepcopy(result)
    else:
        result = unavailable()
    if record.get("ok"):
        return cached_result(record, "STALE_LAST_SUCCESS")
    return copy.deepcopy(result)


def research() -> dict:
    """Public Europe PMC paper metadata; never presented as instrument telemetry."""
    query = urlencode({"query": '("Caenorhabditis elegans" OR "C. elegans")',
                       "format": "json", "pageSize": "6", "sort": "FIRST_PDATE_D desc"})
    try:
        data = get_json("https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + query)
        result_list = data.get("resultList")
        if not isinstance(result_list, dict):
            raise SourceUnavailable("LITERATURE_RESPONSE_INVALID")
        rows = result_list.get("result")
        if not isinstance(rows, list) or len(rows) > 6:
            raise SourceUnavailable("LITERATURE_RESPONSE_INVALID")
        clean = []
        for row in rows:
            if not isinstance(row, dict):
                raise SourceUnavailable("LITERATURE_RESPONSE_INVALID")
            clean.append({key: str(row.get(key) or "")[:240]
                          for key in ("id", "title", "authorString", "pubYear", "doi")})
        return {"state": "LIVE_PUBLIC_METADATA", "provider": "Europe PMC",
                "retrieved_at": datetime.now(timezone.utc).isoformat(), "papers": clean}
    except (SourceUnavailable, OSError, KeyError, TypeError, ValueError):
        return {"state": "UNAVAILABLE", "provider": "Europe PMC",
                "retrieved_at": None, "papers": []}

def content_digest(doc) -> str | None:
    """SHA-256 of canonical JSON for one validated scientific document.

    This identifies protocol/eval content. It is not the fleet dataset
    revision and it is not a witness signature or scientific approval.
    """
    if not isinstance(doc, dict) or not doc:
        return None
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def summary(s: dict) -> dict:
    docs = s.get("docs") or {}
    fleet, protocol = docs.get("fleet") or {}, docs.get("protocol") or {}
    witness, heldout = docs.get("witness") or {}, docs.get("heldout") or {}
    try:
        age = (datetime.now(timezone.utc) - utc(fleet.get("captured_at"))).total_seconds()
    except (SourceUnavailable, TypeError, KeyError, ValueError):
        age = None
    telemetry_state = ("FRESH" if age is not None and 0 <= age <= 900
                       else "STALE" if age is not None else "UNKNOWN")
    entries = fleet.get("groups")
    # Missing provider evidence is unavailable, not a measured zero.
    itemized = len(entries) if isinstance(entries, list) else None
    not_found = (sum(row.get("status") == "not-found" for row in entries)
                 if isinstance(entries, list) else None)
    return {"source_state": s["source_state"], "source_kind": s["source_kind"],
            "dataset_id": DATASET, "dataset_revision": s["dataset_revision"],
            "readback_at": s["retrieved_at"],
            "source_snapshot_at": fleet.get("captured_at"),
            "producer_telemetry_state": telemetry_state,
            "producer_snapshot_age_seconds": int(age) if age is not None else None,
            "provider_reported_groups": (fleet.get("totals") or {}).get("groups"),
            "provider_reported_active": (fleet.get("totals") or {}).get("active"),
            "operator_itemized": itemized,
            "operator_not_found_itemized": not_found,
            "not_found_count_is_live_health": False,
            "witness_records": (len(witness["records"])
                                if isinstance(witness.get("records"), list) else None),
            "protocol_frozen": (protocol.get("freeze") or {}).get("frozen"),
            "heldout_verdict": heldout.get("overall_verdict", "UNAVAILABLE"),
            "protocol_digest": content_digest(protocol),
            "heldout_digest": content_digest(heldout),
            "bench_digest": content_digest(docs.get("bench")),
            "witness_series_status": (witness.get("series_status")
                                      if isinstance(witness.get("series_status"), str) else None),
            "wetlab_instrument_state": "NOT_CONNECTED", "signature_verified": False,
            "independent_lab_verified": False,
            "claim": "Public source readback, not experimental measurements"}

def fresh(s: dict) -> bool:
    return s.get("source_state") in {"PUBLIC_DATASET_READBACK", "RECENT_READBACK_CACHE"}

def producer_fresh(s: dict) -> bool:
    return summary(s)["producer_telemetry_state"] == "FRESH"
