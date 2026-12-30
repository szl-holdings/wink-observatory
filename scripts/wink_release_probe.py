#!/usr/bin/env python3
"""Bounded public WINK deployment witness: read-only, independent of PR-head CI.

This observer never deploys, signs, authorizes, retries mutating calls, or reads
tokens. GitHub protected-main identity, HF repository revision, provider SDK,
actual HTTP application routing, declared source and experimental evidence are
different assertions. Every unknown or mismatch is an explicit HOLD.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

REPO = "szl-holdings/wink-observatory"
SPACE = "SZLHOLDINGS/wink-observatory"
MAIN_URL = "https://api.github.com/repos/" + REPO + "/git/ref/heads/main"
SPACE_URL = "https://huggingface.co/api/spaces/" + SPACE
APP_URL = "https://szlholdings-wink-observatory.hf.space"  # Docker origin only
STATIC_URL = "https://szlholdings-wink-observatory.static.hf.space"
STATIC_ROUTES = ("/index.html", "/style.css")  # static root redirects to index
ROUTES = ("/", "/healthz", "/readyz", "/api/v1/build-info",
          "/api/v1/observatory", "/api/v1/acceptance-audit")
SHA40 = re.compile(r"[a-f0-9]{40}\Z")
MAX_BODY = 131072
ROOT = Path(__file__).resolve().parents[1]
ASSETS = {"/": "index.html", "/szl-holo-v2.css": "szl-holo-v2.css",
          "/szl-holo-v2.js": "szl-holo-v2.js",
          "/vendor/OrbitControls.js": "vendor/OrbitControls.js",
          "/vendor/three.module.min.js": "vendor/three.module.min.js"}
CONFIGS = ("/dashboard/config", "/config")
EXTRA = ("/dashboard/", *CONFIGS, *(p for p in ASSETS if p != "/"))
FIXED = {*(APP_URL + p for p in EXTRA), MAIN_URL, SPACE_URL, *(APP_URL + p for p in ROUTES),
         *(STATIC_URL + p for p in STATIC_ROUTES)}
JSON_ROUTES = {*(APP_URL + p for p in CONFIGS), MAIN_URL, SPACE_URL, *(APP_URL + p for p in ROUTES if p != "/")}


class Unavailable(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Unavailable("REDIRECT_DENIED")


@dataclass(frozen=True)
class Readback:
    http: int | None
    payload: dict | None = None
    sha256: str | None = None


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise Unavailable("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _nonfinite(_):
    raise Unavailable("NONFINITE_JSON")


def get(url: str) -> Readback:
    """Public, allowlisted HTTPS GET only. No proxy, auth, cookies or redirects."""
    if url not in FIXED:
        raise Unavailable("UNAPPROVED_ENDPOINT")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    req = Request(url, headers={"Accept": "application/json, text/html, */*;q=0.1",
                                "User-Agent": "SZL-WINK-Release-Readback/1",
                                "Cache-Control": "no-cache, no-store"}, method="GET")
    limit = 1024 * 1024 if url == APP_URL + "/vendor/three.module.min.js" else MAX_BODY
    try:
        with opener.open(req, timeout=8) as resp:
            if resp.geturl() != url:
                raise Unavailable("HTTP_REDIRECT_REFUSED")
            status = int(resp.status)
            raw = resp.read(limit + 1)
    except HTTPError as exc:
        code = int(exc.code)
        exc.close()
        return Readback(code)
    except (URLError, TimeoutError, OSError, Unavailable):
        return Readback(None)
    if len(raw) > limit:
        return Readback(None)
    digest = sha256(raw).hexdigest()
    if status != 200:
        return Readback(status, sha256=digest)
    if url in JSON_ROUTES:
        try:
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                              parse_constant=_nonfinite)
        except (UnicodeError, ValueError, RecursionError):
            return Readback(200, sha256=digest)
        if not isinstance(body, dict):
            return Readback(200, sha256=digest)
        return Readback(200, payload=body, sha256=digest)
    return Readback(200, sha256=digest)


def _valid_sha(x: Any) -> bool:
    return isinstance(x, str) and SHA40.fullmatch(x) is not None


def _http_status(value: Readback) -> str:
    return "UNAVAILABLE" if value.http is None else str(value.http)


def _dashboard_css() -> str:
    """Read the literal stylesheet without importing or booting the UI in CI."""
    tree = ast.parse((ROOT / "backend/ui.py").read_text(encoding="utf-8"))
    values = [node.value.value for node in tree.body
              if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
              and any(isinstance(t, ast.Name) and t.id == "CSS" for t in node.targets)]
    if len(values) != 1 or not isinstance(values[0], str) or ".hero" not in values[0]:
        raise Unavailable("DASHBOARD_STYLESHEET_UNKNOWN")
    return values[0].strip()


def _current_snapshot(ready: dict, ev: dict, now: datetime) -> bool:
    # A refresh can straddle two HTTP reads. Never combine different revisions
    # or different retrievals into one claim of freshness.
    states = ("PUBLIC_DATASET_READBACK", "RECENT_READBACK_CACHE")
    if not (ready.get("public_dataset") == "READABLE"
            and ready.get("scientific_ready") is False
            and ev.get("dataset_id") == "SZLHOLDINGS/wink-observatory-data"
            and _valid_sha(ev.get("dataset_revision"))
            and all(obj.get("source_state") in states
                    and obj.get("producer_telemetry_state") == "FRESH" for obj in (ready, ev))
            and all(ready.get(k) == ev.get(k) for k in ("dataset_revision", "readback_at"))):
        return False
    try:
        read = datetime.fromisoformat(ev["readback_at"].replace("Z", "+00:00"))
        produced = datetime.fromisoformat(ev["source_snapshot_at"].replace("Z", "+00:00"))
        return (produced <= read <= now
                and 0 <= (now - read).total_seconds() <= 60
                and 0 <= (now - produced).total_seconds() <= 900)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


def observe(fetch=get, *, expected_main=None, expected_hub=None, now=None) -> dict:
    """A transport/source readback is not an approval, signature, or scientific pass."""
    checks = [MAIN_URL, SPACE_URL, *(APP_URL + p for p in (*ROUTES, *EXTRA)),
              *(STATIC_URL + p for p in STATIC_ROUTES)]
    data = {}
    for url in checks:
        try:
            observation = fetch(url)
            if not isinstance(observation, Readback):
                observation = Readback(None)
        except (OSError, ValueError, TypeError, TimeoutError):
            observation = Readback(None)
        data[url] = observation
    gh = data[MAIN_URL]
    hf = data[SPACE_URL]
    main = None
    if gh.http == 200 and isinstance(gh.payload, dict):
        ref = gh.payload
        sha = (ref.get("object") or {}).get("sha") if isinstance(ref.get("object"), dict) else None
        if ref.get("ref") == "refs/heads/main" and _valid_sha(sha):
            main = sha
    space_sha, sdk, stage, runtime_sha = None, None, None, None
    if hf.http == 200 and isinstance(hf.payload, dict) and hf.payload.get("id") == SPACE \
            and hf.payload.get("private") is False:
        obj = hf.payload
        space_sha = obj.get("sha") if _valid_sha(obj.get("sha")) else None
        card = obj.get("cardData")
        runtime = obj.get("runtime")
        sdk = card.get("sdk") if isinstance(card, dict) else None
        stage = runtime.get("stage") if isinstance(runtime, dict) else None
        if isinstance(runtime, dict) and _valid_sha(runtime.get("sha")):
            runtime_sha = runtime["sha"]
    routes = {path: _http_status(data[APP_URL + path]) for path in ROUTES}
    static_routes = {path: _http_status(data[STATIC_URL + path])
                     for path in STATIC_ROUTES}
    static_serving = (sdk == "static"
                      and all(static_routes[path] == "200" for path in STATIC_ROUTES))
    build = data[APP_URL + "/api/v1/build-info"]
    declared = build.payload.get("declared_source_revision") if isinstance(build.payload, dict) else None
    telemetry = data[APP_URL + "/api/v1/observatory"]
    ev = telemetry.payload if isinstance(telemetry.payload, dict) else None
    audit = data[APP_URL + "/api/v1/acceptance-audit"]
    science = audit.payload if isinstance(audit.payload, dict) else None
    declared_source_match = bool(_valid_sha(main) and declared == main
                                 and build.payload.get("github_repo") == REPO
                                 and build.payload.get("source_authority") == "PUBLISHER_DECLARATION_ONLY")
    running_child = bool(space_sha and space_sha == runtime_sha)
    pinned = (expected_main is None and expected_hub is None) or (
        _valid_sha(expected_main) and _valid_sha(expected_hub)
        and (main, space_sha) == (expected_main, expected_hub))
    assets = {}
    for route, filename in ASSETS.items():
        got = data[APP_URL + route]
        try:
            digest = sha256((ROOT / "frontend" / filename).read_bytes()).hexdigest()
            assets[route] = got.http == 200 and got.sha256 == digest
        except OSError:
            assets[route] = False
    try:
        css = _dashboard_css()
    except (OSError, ValueError, SyntaxError):
        css = None
    configs = {}
    for path in CONFIGS:
        config = data[APP_URL + path]
        value = config.payload.get("css") if isinstance(config.payload, dict) else None
        configs[path] = config.http == 200 and isinstance(value, str) and value.strip() == css
    dashboard_ok = data[APP_URL + "/dashboard/"].http == 200 and all(configs.values())
    producer_state = ev.get("producer_telemetry_state") if ev else None
    http_root = routes["/"] == "200"
    route_statuses = [routes[p] for p in ROUTES if p != "/readyz"]
    all_http = http_root and all(code == "200" for code in route_statuses)
    ready_status = routes["/readyz"]
    provider_running = (sdk == "docker" and stage == "RUNNING")
    code_valid = (science is not None and science.get("overall_admission") == "HOLD"
                  and science.get("independent_evaluation_verified") is False)
    parity_declared = all_http and declared_source_match
    upstream_fresh = producer_state == "FRESH"
    # The HTML/UI can be reachable even while a producer is stale. Those are
    # different readiness dimensions and must not be collapsed to one green bit.
    app_transport_ok = (provider_running and running_child and pinned and parity_declared
                        and all(assets.values()) and dashboard_ok and code_valid
                        and (data[APP_URL + "/healthz"].payload or {}).get("process") == "SERVING")
    ready = data[APP_URL + "/readyz"].payload
    observed = now or datetime.now(timezone.utc)
    telemetry_ready = bool(ready_status == "200" and telemetry.http == 200
                           and isinstance(ready, dict) and ev and _current_snapshot(ready, ev, observed))
    blockers = []
    if main is None: blockers.append("GITHUB_PROTECTED_MAIN_UNAVAILABLE")
    if space_sha is None: blockers.append("HF_SPACE_REVISION_UNAVAILABLE")
    if not pinned: blockers.append("RELEASE_REVISION_PIN_MISMATCH")
    if sdk == "docker":
        if not running_child: blockers.append("HF_RUNNING_REVISION_NOT_CONFIRMED")
        if not dashboard_ok: blockers.append("DASHBOARD_CONFIG_OR_CSS_UNAVAILABLE")
        if (data[APP_URL + "/healthz"].payload or {}).get("process") != "SERVING":
            blockers.append("PROCESS_NOT_SERVING")
        blockers.extend("SERVED_ASSET_MISMATCH:" + p for p, ok in assets.items() if not ok)
        if upstream_fresh and not telemetry_ready: blockers.append("DATASET_READBACK_NOT_CONFIRMED")
    if sdk != "docker": blockers.append("HF_DOCKER_SDK_NOT_DEPLOYED")
    if stage != "RUNNING": blockers.append("HF_RUNTIME_NOT_RUNNING")
    if sdk == "static" and not static_serving: blockers.append("STATIC_FRONTEND_NOT_REACHABLE")
    if not http_root: blockers.append("PYTHON_DOCKER_ROOT_NOT_HTTP_200")
    for p in ROUTES[1:]:
        if routes[p] != "200":
            blockers.append("DOCKER_ROUTE_UNAVAILABLE:" + p + ":HTTP_" + routes[p])
    if not declared_source_match: blockers.append("DEPLOYED_BUILD_SOURCE_NOT_EQUAL_MAIN")
    if not code_valid: blockers.append("SCIENTIFIC_GATE_REPORT_UNAVAILABLE")
    if not upstream_fresh: blockers.append("UPSTREAM_PRODUCER_NOT_FRESH")
    # No self-reported build flag or GitHub CI check can establish the independent
    # deployment witness or authorize experiments. A second issuer is required.
    return {
        "schema": "wink.deployment-independent-readback/v1",
        "source": REPO, "space": SPACE,
        "observed_at_utc": observed.isoformat(),
        "hf_running_revision": runtime_sha,
        "expected_main_sha": expected_main,
        "expected_hf_revision": expected_hub,
        "running_revision_matches_hub": running_child,
        "viewer_assets_match_checkout": assets,
        "dashboard_http": _http_status(data[APP_URL + "/dashboard/"]),
        "dashboard_config_matches_checkout": configs,
        "matched_dataset_revision": ev.get("dataset_revision") if telemetry_ready else None,
        "matched_readback_at": ev.get("readback_at") if telemetry_ready else None,
        "github_main_sha": main,
        "hf_space_revision": space_sha,
        "hf_sdk": sdk, "hf_provider_runtime_stage": stage,
        "static_site_origin": STATIC_URL,
        "static_http_get_statuses": static_routes,
        "static_frontend_reachable": static_serving,  # HTTP only, not JavaScript boot
        "static_client_render_verified": False,  # real browser required separately
        "static_client_boot_state": "NOT_ESTABLISHED_BY_HTTP_GET",
        "static_frontend_state": ("PUBLIC_STATIC_UI_REACHABLE" if static_serving
                                  else "STATIC_UI_NOT_CONFIRMED" if sdk == "static"
                                  else "NOT_APPLICABLE_TO_DOCKER"),
        "static_served_index_sha256": data[STATIC_URL + "/index.html"].sha256,
        "static_source_byte_parity_independently_verified": False,
        "docker_application_origin": APP_URL,
        "docker_root_http_200": http_root,
        "http_get_statuses": routes,  # legacy name: Docker-form origin ONLY
        "http_root_reachable": http_root,
        "all_non_readiness_routes_http_200": all_http,
        "readyz_http_status": ready_status,
        "app_transport_state": "HTTP_REACHABLE_SOURCE_DECLARATION_MATCH"
        if app_transport_ok else "HOLD",
        "telemetry_readiness": "CURRENT_PRODUCER" if telemetry_ready else "STALE_OR_UNAVAILABLE",
        "declared_runtime_source_sha": declared if _valid_sha(declared) else None,
        "declared_source_matches_current_main": declared_source_match,
        "source_byte_parity_independently_verified": False,
        "source_identity_state": "DECLARED_MATCH_NOT_INDEPENDENT_PARITY"
        if parity_declared else "UNVERIFIED_OR_MISMATCH",
        "producer_telemetry_state": producer_state or "UNAVAILABLE",
        "scientific_acceptance_report_present": code_valid,
        "scientific_admission": "HOLD",
        "partner_data_rights_verified": False,
        "owner_countersignatures_verified": False,
        "gpu_training_active_verified": False,
        "environment_reviewers_verified": False,
        "independent_runtime_verified": False,
        "deployment_state": "HTTP_REACHABLE_UNADMITTED"
        if app_transport_ok else "HOLD",
        "release_admission": "HOLD",
        "blockers": blockers or ["INDEPENDENT_RUNTIME_AND_OWNER_ATTESTATION_MISSING"],
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, help="Write public evidence report, not deployment")
    p.add_argument("--strict-transport", action="store_true",
                   help="Fail when public app routes, Docker SDK or source declaration are absent; telemetry may remain stale")
    p.add_argument("--expected-main", help="Reviewed GitHub source SHA")
    p.add_argument("--expected-hub", help="Published Hub child SHA")
    args = p.parse_args()
    if args.strict_transport or args.expected_main is not None or args.expected_hub is not None:
        if not (_valid_sha(args.expected_main) and _valid_sha(args.expected_hub)):
            p.error("Supply both the reviewed main SHA and published Hub child SHA")
    report = observe(expected_main=args.expected_main, expected_hub=args.expected_hub)
    raw = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(raw, encoding="utf-8", newline="\n")
    print(raw, end="")
    if args.strict_transport and report["deployment_state"] != "HTTP_REACHABLE_UNADMITTED":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
