#!/usr/bin/env python3
"""Independent, read-only public WINK browser deployment witness.

A *green observation job* is never proof that the provider application
works. This tool records the real public browser state plus exact GitHub and
HF source identities. A known broken page is OBSERVED_CLIENT_BOOT_HOLD rather
than an unreported or fabricated deployment. No tokens or provider writes.

Use only the reviewed public HTTPS origins from wink_release_probe and
wink_browser_smoke; do not invoke either owner publisher.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from runpy import run_path
from typing import Any


ROOT = Path(__file__).resolve().parent
SPACE = "SZLHOLDINGS/wink-observatory"
STATIC_URL = "https://szlholdings-wink-observatory.static.hf.space/index.html"


DOCKER_URL = "https://szlholdings-wink-observatory.hf.space/"


def _load(name: str, fn: str):
    return run_path(str(ROOT / name), run_name="_public_monitor")[fn]


_VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
_DASHBOARD_PHASES = {
    "context", "navigation", "banner", "heading", "notice", "return_link",
    "fonts_and_layout", "measurement", "validation", "context_close",
}


def _bounded_int(value: Any, low: int, high: int) -> int | None:
    return value if type(value) is int and low <= value <= high else None


def _viewport_report(view: Any, size: tuple[int, int]) -> dict:
    """Export only fixed labels and bounded measurements, never browser payloads."""
    v = view if isinstance(view, dict) else {}
    url = DOCKER_URL + "dashboard/"
    http = _bounded_int(v.get("http"), 100, 599)
    overflow = _bounded_int(v.get("horizontal_overflow_px"), 0, 65535)
    errors = _bounded_int(v.get("js_error_count"), 0, 65535)
    css = v.get("css_verified")
    if type(css) is not bool:
        css = None
    elif css:
        css = (v.get("gradient") is True and v.get("radius") == "16px"
               and v.get("padding") == "25px")
    verified = (
        (v.get("width"), v.get("height")) == size
        and v.get("url") == v.get("response_url") == url and http == 200
        and all(v.get(k) is True for k in ("verified", "heading_visible", "notice_visible",
                                           "return_link_verified"))
        and css is True and overflow == 0 and errors == 0
    )
    phase = v.get("phase")
    if verified:
        phase = "complete"
    elif type(phase) is not str or phase not in _DASHBOARD_PHASES:
        phase = "unknown" if v else "unavailable"
    return {
        "verified": verified,
        "phase": phase,
        "http": http,
        "css_verified": css,
        "horizontal_overflow_px": overflow,
        "js_error_count": errors,
    }


def _dashboard_report(browser: dict) -> dict:
    views = browser.get("dashboard_viewports")
    if not isinstance(views, dict):
        views = {}
    return {name: _viewport_report(views.get(name), size) for name, size in _VIEWPORTS.items()}


def classify(browser: Any, transport: Any) -> dict:
    """No remote calls; strict separation of observed browser boot vs admission."""
    if not isinstance(browser, dict):
        browser = {}
    if not isinstance(transport, dict):
        transport = {}

    main = transport.get("github_main_sha")
    hf_sha = transport.get("hf_space_revision")
    sdk = transport.get("hf_sdk")
    static_get = transport.get("static_http_get_statuses")
    static_http = (isinstance(static_get, dict) and
                   static_get.get("/index.html") == "200" and
                   static_get.get("/style.css") == "200")
    metadata = (isinstance(main, str) and re.fullmatch(r"[0-9a-f]{40}", main)
                and isinstance(hf_sha, str) and re.fullmatch(r"[0-9a-f]{40}", hf_sha)
                and sdk in ("static", "docker"))
    expected_url = DOCKER_URL if sdk == "docker" else STATIC_URL
    same_origin = browser.get("url") == expected_url
    docker_http = transport.get("docker_root_http_200") is True
    first_draws = browser.get("webgl_draw_calls_before")
    later_draws = browser.get("webgl_draw_calls_after")
    pixel_proof = (type(first_draws) is int and first_draws >= 100 and
                   type(later_draws) is int and later_draws > first_draws and
                   browser.get("canvas_pixel_change_observed") is True and
                   browser.get("navigation_click_active") is True and
                   browser.get("protocol_panel_rendered") is True and
                   browser.get("has_webgl") is True and
                   browser.get("js_exceptions") == [] and
                   browser.get("feed_badge") in ("STALE SNAPSHOT", "PUBLIC SNAPSHOT"))
    good_browser = (browser.get("actual_browser_render_verified") is True and
                    browser.get("state") == "SOURCE_AND_3D_CLIENT_BOOT_VERIFIED" and
                    same_origin and browser.get("http") == 200 and pixel_proof and
                    browser.get("provider_writes") is False and
                    browser.get("training_started") is False and
                    browser.get("independent_scientific_validation") is False)

    viewports = _dashboard_report(browser) if sdk == "docker" else None
    dashboard = (viewports is not None and browser.get("dashboard_render_verified") is True
                 and browser.get("dashboard_url") == DOCKER_URL + "dashboard/"
                 and all(view["verified"] for view in viewports.values()))
    reported_browser_state = browser.get("state")
    recognized_browser_states = {
        "SOURCE_AND_3D_CLIENT_BOOT_VERIFIED",
        "HOLD_CLIENT_BOOT_OR_DATA_UNAVAILABLE",
        "HTTP_NOT_200",
    }
    if not metadata or reported_browser_state not in recognized_browser_states:
        status = "INCOMPLETE_PUBLIC_OBSERVATION"
    elif sdk == "docker":
        docker_browser = (good_browser and browser.get("itemized_node_count_verified") is True
                          and type(browser.get("itemized_worm_nodes")) is int
                          and 1 <= browser["itemized_worm_nodes"] <= 256)
        status = ("PUBLIC_DOCKER_CLIENT_BOOT_OBSERVED" if docker_http and docker_browser and dashboard
                  else "PUBLIC_DOCKER_CLIENT_BOOT_HOLD")
    elif not static_http:
        status = "STATIC_HTTP_UNAVAILABLE"
    elif good_browser:
        status = "PUBLIC_STATIC_CLIENT_BOOT_OBSERVED"
    else:
        status = "PUBLIC_STATIC_CLIENT_BOOT_HOLD"

    return {
        "schema": "wink.public-browser-runtime-witness/v1",
        "observed_utc": datetime.now(timezone.utc).isoformat(),
        "source_repo": "szl-holdings/wink-observatory",
        "github_main_sha": main,
        "hf_repo": SPACE,
        "hf_revision": hf_sha,
        "hf_sdk": sdk,
        "public_origin": expected_url,
        "public_docker_http_reachable": docker_http,
        "public_static_http_reachable": bool(static_http),
        "browser_observation_state": browser.get("state", "UNAVAILABLE"),
        "browser_failure_type": browser.get("reason_type"),
        "browser_badge": browser.get("feed_badge"),
        "browser_feed_detail": browser.get("feed_detail"),
        "browser_webgl_draws_before": browser.get("webgl_draw_calls_before"),
        "browser_webgl_draws_after": browser.get("webgl_draw_calls_after"),
        "browser_canvas_pixel_change_observed": browser.get("canvas_pixel_change_observed"),
        "public_itemized_node_count": browser.get("itemized_worm_nodes")
        if browser.get("itemized_node_count_verified") is True else None,
        "public_itemized_node_count_verified": browser.get("itemized_node_count_verified") is True,
        "public_itemized_node_count_state": browser.get("itemized_node_count_state", "UNAVAILABLE"),
        "browser_js_exceptions": browser.get("js_exceptions"),
        "root_viewer_render_verified": bool(good_browser),
        "dashboard_render_verified": dashboard if sdk == "docker" else None,
        "dashboard_viewports": viewports,
        "dashboard_observation": ("PASS" if dashboard else "HOLD") if sdk == "docker" else "NOT_APPLICABLE",
        "running_revision_matches_hub": transport.get("running_revision_matches_hub") is True,
        "public_client_boot_verified": status in {"PUBLIC_STATIC_CLIENT_BOOT_OBSERVED", "PUBLIC_DOCKER_CLIENT_BOOT_OBSERVED"},
        "deployment_observation": status,
        "source_byte_parity_independently_verified": False,
        "verified_owner_release_approval": False,
        "independent_scientific_validation": False,
        "live_wetlab_instrument_verified": False,
        "gpu_training_active_verified": False,
        "provider_writes": False,
        "release_admission": "HOLD",
        "public_source_probe_blockers": list(transport.get("blockers", []))[:20]
        if isinstance(transport.get("blockers"), list) else [],
    }


def _revision_state(before: dict, after: dict) -> str:
    """Compare observations at both ends of Chromium, never infer continuous uptime."""
    if not isinstance(after, dict):
        return "UNAVAILABLE"
    sdk = before.get("hf_sdk")
    if sdk not in ("static", "docker") or after.get("hf_sdk") not in ("static", "docker"):
        return "UNAVAILABLE"
    if sdk != after.get("hf_sdk"):
        return "CHANGED"
    fields = ["github_main_sha", "hf_space_revision"]
    if sdk == "docker":
        fields.extend(("hf_running_revision", "declared_runtime_source_sha"))
    for field in fields:
        values = (before.get(field), after.get(field))
        if not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v) for v in values):
            return "UNAVAILABLE"
        if values[0] != values[1]:
            return "CHANGED"
    if sdk == "docker" and any(
        snapshot["hf_running_revision"] != snapshot["hf_space_revision"]
        or snapshot.get("running_revision_matches_hub") is not True
        or snapshot.get("hf_provider_runtime_stage") != "RUNNING"
        for snapshot in (before, after)
    ):
        return "NOT_RUNNING_AT_HUB_REVISION"
    return "SAME_REVISIONS_BEFORE_AND_AFTER"


def observe() -> dict:
    # Each target is fixed in source. The order avoids claiming a working
    # frontend based on HTTP metadata alone.
    read_transport = _load("wink_release_probe.py", "observe")
    transport = read_transport()
    try:
        target = "docker" if transport.get("hf_sdk") == "docker" else "public"
        browser = _load("wink_browser_smoke.py", "observe")(target)
    except Exception as exc:
        # Playwright has its own Error/TimeoutError hierarchy. Keep the
        # already-read transport evidence and a bounded, non-sensitive
        # diagnostic rather than losing the entire receipt on browser failure.
        browser = {"state": "BROWSER_UNAVAILABLE",
                   "reason_type": type(exc).__name__[:80]}
    record = classify(browser, transport)
    try:
        state = _revision_state(transport, read_transport())
    except (OSError, ValueError, RuntimeError, TimeoutError):
        state = "UNAVAILABLE"
    record["browser_revision_check"] = state
    if state != "SAME_REVISIONS_BEFORE_AND_AFTER":
        # A viewport may have rendered without being attributable to this release.
        # Retain bounded diagnostics, discard positive release-specific conclusions.
        record.update(
            deployment_observation="INCOMPLETE_PUBLIC_OBSERVATION",
            public_client_boot_verified=False,
            public_itemized_node_count_verified=False,
            public_itemized_node_count=None,
            public_itemized_node_count_state="UNAVAILABLE",
            root_viewer_render_verified=False,
            dashboard_render_verified=False if record["hf_sdk"] == "docker" else None,
            dashboard_observation="HOLD" if record["hf_sdk"] == "docker" else "NOT_APPLICABLE",
        )
        for view in (record.get("dashboard_viewports") or {}).values():
            view["verified"] = False
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True,
                        help="Archive bounded public-only readback JSON")
    args = parser.parse_args()
    try:
        record = observe()
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        record = classify(
            {"state": "BROWSER_UNAVAILABLE", "reason_type": type(exc).__name__},
            {},
        )
    dest = args.output
    dest.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(record, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    dest.write_text(body, encoding="utf-8", newline="\n")
    print(json.dumps(record, sort_keys=True, ensure_ascii=True))
    # A known failed public boot is a valid observed HOLD, not an exception.
    # Infrastructure/browser/metadata unavailability fails the observer.
    return 2 if record["deployment_observation"] == "INCOMPLETE_PUBLIC_OBSERVATION" else 0


if __name__ == "__main__":
    raise SystemExit(main())
