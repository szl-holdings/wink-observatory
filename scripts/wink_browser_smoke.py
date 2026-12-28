#!/usr/bin/env python3
"""Real Chromium WINK viewer and Docker dashboard witness (never deployment authority).

Tests actual JavaScript execution, public pinned-data readback, populated
panels, WebGL canvas and navigation—not merely an HTTP 200. No tokens,
provider writes, lab private records, GPU jobs, mail or browser mutations
outside the current public/localhost page.

Usage:
  python scripts/wink_browser_smoke.py --target local
  python scripts/wink_browser_smoke.py --target public

Playwright/Chromium is a test-only dependency on the operator host.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from hashlib import sha256
from time import monotonic

LOCAL = "http://127.0.0.1:18760/frontend/index.html"
PUBLIC = "https://szlholdings-wink-observatory.static.hf.space/index.html"
TARGETS = {"local": LOCAL, "public": PUBLIC,
           "container": "http://127.0.0.1:17860/",
           "docker": "https://szlholdings-wink-observatory.hf.space/"}
SOURCE_STATES = {"STALE SNAPSHOT", "PUBLIC SNAPSHOT"}
NO_DATA_STATES = {"CACHED SNAPSHOT", "OFFLINE BASELINE"}


def node_count_admission(target: str, count: object) -> tuple[bool, bool]:
    """Split optional PUBLIC node metrics from mandatory LOCAL instrumentation.

    The deployed static client at d2a0de1 predates the renderedNodes DOM
    property, though it demonstrably renders WebGL with source-fed panels
    and working navigation. An absent count is UNKNOWN, not a measured zero.
    New source candidates must expose their exact bounded itemized count.
    A present but invalid count is never mistaken for legacy absence.
    Returns (node_count_gate, count_was_verified).
    """
    if target not in TARGETS:
        raise ValueError("UNAPPROVED_BROWSER_TARGET")
    if type(count) is int and 1 <= count <= 256:
        return True, True
    if target == "public" and count is None:
        return True, False
    return False, False

BROWSER_ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--use-gl=angle",
                "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
# Count real WebGL draw commands, not just a canvas DOM node/context.
# Bound to the single current browser page, with no effect on provider data.
GL_DRAW_WITNESS = """(() => {
  window.__wink_draw_calls=0;
  for(const klass of [window.WebGLRenderingContext,window.WebGL2RenderingContext]){
    if(!klass) continue;
    for(const name of ['drawArrays','drawElements','drawArraysInstanced','drawElementsInstanced']){
      const f=klass.prototype[name];
      if(typeof f==='function'){
        klass.prototype[name]=function(...args){
          window.__wink_draw_calls++;
          return f.apply(this,args);
        };
      }
    }
  }
})();"""


DASHBOARD_TARGETS = {"container", "docker"}
DASHBOARD_VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}


# Limit readiness checks to fonts and geometry used by the visible banner.
# Gradio can still be streaming data or loading unrelated panels.
DASHBOARD_LAYOUT_READY = """async () => {
    const hero = document.querySelector(".hero");
    if (!hero) return false;
    const elements = [hero, ...hero.querySelectorAll("h1, strong, a")];
    let prior;
    for (let frame = 0; frame < 3; frame++) {
        await new Promise(resolve => requestAnimationFrame(resolve));
        const current = [document.documentElement.scrollWidth, innerWidth];
        for (const node of elements) {
            const rect = node.getBoundingClientRect();
            if (!node.isConnected || !rect.width || !rect.height) return false;
            const style = getComputedStyle(node);
            const font = [style.fontStyle, style.fontWeight, style.fontSize,
                          style.fontFamily].join(" ");
            if (!document.fonts.check(font, node.innerText)) return false;
            current.push(rect.x, rect.y, rect.width, rect.height, font);
        }
        const sample = JSON.stringify(current);
        if (prior && sample !== prior) return false;
        prior = sample;
    }
    return true;
}"""


def _dashboard_viewport(browser, root: str, width: int, height: int) -> dict:
    """Inspect the mounted Gradio banner in a fresh browser context."""
    url = root + "dashboard/"
    view = {"width": width, "height": height, "verified": False}
    errors = []
    phase = "context"
    deadline = monotonic() + 45

    def remaining_ms():
        remaining = int((deadline - monotonic()) * 1000)
        if remaining <= 0:
            raise TimeoutError("Dashboard deadline exceeded")
        return remaining

    try:
        with browser.new_context(viewport={"width": width, "height": height}) as context:
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
            phase = "navigation"
            response = page.goto(url, wait_until="domcontentloaded", timeout=remaining_ms())
            view["http"] = response.status if response else None
            if response is None or response.url != url or page.url != url:
                return {**view, "phase": phase, "reason_type": "UNEXPECTED_DASHBOARD_ORIGIN"}
            if response.status != 200:
                return {**view, "phase": phase, "reason_type": "HTTP_NOT_200"}

            hero = page.locator(".hero")
            heading = hero.get_by_role("heading", name="SZL WINK Observatory", exact=True)
            notice = hero.get_by_text("SCIENTIFIC ADMISSION ON HOLD")
            link = hero.get_by_role("link", name="Return to the interactive 3D observatory",
                                    exact=True)
            for phase, locator in (("banner", hero), ("heading", heading),
                                   ("notice", notice), ("return_link", link)):
                locator.wait_for(state="visible", timeout=remaining_ms())
            phase = "fonts_and_layout"
            page.wait_for_function(DASHBOARD_LAYOUT_READY, timeout=remaining_ms())
            phase = "measurement"
            layout = hero.evaluate("""el => {
                const style = getComputedStyle(el);
                return {
                    gradient: style.backgroundImage.includes("linear-gradient("),
                    radius: style.borderRadius,
                    padding: style.padding,
                    horizontal_overflow_px: document.documentElement.scrollWidth - innerWidth
                };
            }""", timeout=remaining_ms())
            view.update(layout)
            view.update(
                css_verified=(layout["gradient"] is True and layout["radius"] == "16px"
                              and layout["padding"] == "25px"),
                heading_visible=heading.is_visible(),
                notice_visible=notice.is_visible(),
                return_link_verified=link.is_visible() and link.evaluate(
                    "a => a.href", timeout=remaining_ms()) == root,
                js_error_count=len(errors),
                url=page.url if page.url == url else None,
                response_url=response.url,
            )
            view["verified"] = (view["url"] == url and view["css_verified"]
                                and view["heading_visible"] and view["notice_visible"]
                                and view["return_link_verified"] and not errors
                                and layout["horizontal_overflow_px"] == 0)
            if not view["verified"]:
                view["phase"] = "validation"
            phase = "context_close"
    except Exception as exc:
        # Retain the root viewer and other viewport evidence on browser failures.
        return {**view, "verified": False, "phase": phase, "reason_type": type(exc).__name__[:80]}
    return view


def _dashboard(browser, target: str) -> dict:
    root = TARGETS[target]
    views = {name: _dashboard_viewport(browser, root, *size)
             for name, size in DASHBOARD_VIEWPORTS.items()}
    return {"dashboard_url": root + "dashboard/", "dashboard_viewports": views,
            "dashboard_render_verified": all(v["verified"] is True for v in views.values())}


def observe(target: str) -> dict:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    url = TARGETS[target]
    with sync_playwright() as provider:
        browser = provider.chromium.launch(headless=True, args=BROWSER_ARGS)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.add_init_script(GL_DRAW_WITNESS)
            errors: list[str] = []
            page.on("pageerror", lambda exception: errors.append(str(exception)[:220]))
            status = page.goto(url, wait_until="domcontentloaded", timeout=25000)
            # Playwright follows redirects. Attribute evidence to the observed
            # document, never merely the requested URL.
            if page.url != url or (status is not None and status.url != url):
                return {"schema": "wink.browser-smoke/v1",
                        "state": "UNEXPECTED_BROWSER_ORIGIN",
                        "http": status.status if status else None,
                        "actual_browser_render_verified": False,
                        "url": page.url, "requested_url": url,
                        "response_url": status.url if status else None}
            if status is None or status.status != 200:
                return {"schema": "wink.browser-smoke/v1", "state": "HTTP_NOT_200",
                        "http": status.status if status else None,
                        "actual_browser_render_verified": False, "url": page.url}
            try:
                page.wait_for_function(
                    """() => {
                      let v=document.getElementById('feedBadge')?.textContent;
                      return ['PUBLIC SNAPSHOT','STALE SNAPSHOT',
                              'CACHED SNAPSHOT','OFFLINE BASELINE'].includes(v);
                    }""",
                    timeout=18000,
                )
            except PlaywrightTimeout:
                pass
            # The redesigned viewer puts the scientific evidence behind native
            # disclosure controls. Exercise the same path a reviewer uses.
            for name in ("evidencePanel", "protoPanel", "batteryPanel"):
                details = page.locator(f"details#{name}")
                if details.count() and details.get_attribute("open") is None:
                    details.locator(":scope > summary").click(timeout=20000)
            visible_evidence = (page.locator("#protoBody").is_visible()
                                and page.locator("#batteryBody").is_visible())
            data = page.evaluate("""() => ({
                holoDeclared:document.documentElement.hasAttribute('data-szl-holo-space-v2'),
                holoStylesheetLoaded:!!document.querySelector('link[data-szl-holo-space-asset="style-v2"]')?.sheet,
                holoNavigationReady:document.documentElement.dataset.szlHoloSurface === 'wink-observatory' &&
                    !!document.querySelector('.szl-holo-nav a[href]'),
                badge:document.getElementById('feedBadge')?.textContent,
                feedTime:document.getElementById('feedTime')?.textContent,
                protocol:document.getElementById('protoBody')?.innerText,
                battery:document.getElementById('batteryBody')?.innerText,
                note:document.getElementById('note')?.innerText,
                canvasWidth:document.querySelector('#c')?.width,
                canvasHeight:document.querySelector('#c')?.height,
                hasWebGL:!!(document.querySelector('#c')?.getContext('webgl2') ||
                          document.querySelector('#c')?.getContext('webgl')),
                navCount:document.querySelectorAll('#navBtns button').length,
                drawCalls:window.__wink_draw_calls||0,
                renderedNodes:(() => {
                    const raw = document.getElementById('feedBadge')?.dataset.renderedNodes;
                    return raw === undefined ? null : Number(raw);
                })()
              })""")
            # The tab is meaningful only if the module actually registered
            # interaction handlers; syntactic HTML without JS would fail.
            before_png = page.locator("canvas#c").screenshot(timeout=45000)
            page.locator('#navBtns button[data-v="worm"]').click(timeout=20000)
            page.wait_for_timeout(650)
            after_png = page.locator("canvas#c").screenshot(timeout=45000)
            post_draws = page.evaluate("window.__wink_draw_calls||0")
            nav_active = page.locator('#navBtns button[data-v="worm"]').get_attribute("class")
            badge = data.get("badge") or "UNKNOWN"
            source_loaded = (badge in SOURCE_STATES and
                             isinstance(data.get("feedTime"), str) and
                             "Dataset " in data["feedTime"] and
                             "producer " in data["feedTime"])
            panels_ready = (
                visible_evidence and
                isinstance(data.get("protocol"), str) and
                "NOT FROZEN" in data["protocol"] and
                isinstance(data.get("battery"), str) and
                "C4 NEUTRAL" in data["battery"] and
                "UNINTERPRETABLE" in data["battery"]
            )
            node_count_gate, node_count_observed = node_count_admission(
                target, data.get("renderedNodes")
            )
            # Legacy public pages predate the shared navigation. New packaged builds
            # and any public page declaring it must load both assets in Chromium.
            holo_required = target in {"local", "container"} or data["holoDeclared"]
            holo_ready = data["holoStylesheetLoaded"] and data["holoNavigationReady"]
            rendered = ((not holo_required or holo_ready) and
                        page.url == url and status.url == url and
                        source_loaded and panels_ready and
                        data.get("hasWebGL") is True and
                        isinstance(data.get("canvasWidth"), int) and
                        data["canvasWidth"] > 100 and
                        data.get("canvasHeight", 0) > 100 and
                        data.get("navCount") == 4 and
                        "active" in (nav_active or "") and
                        data.get("drawCalls",0) >= 100 and
                        node_count_gate and
                        post_draws > data.get("drawCalls",0) and
                        len(before_png) > 15000 and len(after_png) > 15000 and
                        sha256(before_png).digest() != sha256(after_png).digest() and
                        len(errors) == 0)
            result = {
                "schema": "wink.browser-smoke/v1",
                "url": page.url,
                "requested_url": url,
                "response_url": status.url,
                "observed_utc": datetime.now(timezone.utc).isoformat(),
                "state": "SOURCE_AND_3D_CLIENT_BOOT_VERIFIED"
                         if rendered else "HOLD_CLIENT_BOOT_OR_DATA_UNAVAILABLE",
                "http": status.status,
                "feed_badge": badge,
                "feed_detail": data.get("feedTime"),
                "has_webgl": data.get("hasWebGL"),
                "itemized_worm_nodes": data.get("renderedNodes") if node_count_observed else None,
                "itemized_node_count_verified": node_count_observed,
                "itemized_node_count_state": (
                    "DOM_RENDERED_NODE_COUNT_OBSERVED" if node_count_observed
                    else "NOT_EXPOSED_BY_LEGACY_PUBLIC_HTML" if target == "public"
                    and data.get("renderedNodes") is None
                    else "NODE_COUNT_MISSING_OR_INVALID"
                ),
                "webgl_draw_calls_before": data.get("drawCalls"),
                "webgl_draw_calls_after": post_draws,
                "canvas_png_size_bytes": len(before_png),
                "canvas_pixel_change_observed": (sha256(before_png).digest() != sha256(after_png).digest()),
                "holo_assets_required": holo_required,
                "holo_stylesheet_loaded": data["holoStylesheetLoaded"],
                "holo_navigation_ready": data["holoNavigationReady"],
                "protocol_panel_rendered": panels_ready,
                "navigation_click_active": "active" in (nav_active or ""),
                "js_exceptions": errors[:4],
                "actual_browser_render_verified": rendered,
                "hf_source_byte_parity_verified": False,
                "independent_scientific_validation": False,
                "training_started": False,
                "provider_writes": False,
                "lab_instrument_connected": False,
            }
            if target in DASHBOARD_TARGETS:
                # Free the active WebGL renderer before booting Gradio on CPU runners.
                page.close()
                result.update(_dashboard(browser, target))
            return result
        finally:
            browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=tuple(TARGETS), required=True)
    args = parser.parse_args()
    try:
        result = observe(args.target)
    except Exception as exc:
        result = {"schema": "wink.browser-smoke/v1", "state": "BROWSER_UNAVAILABLE",
                  "target": args.target, "reason_type": type(exc).__name__,
                  "actual_browser_render_verified": False,
                  "independent_scientific_validation": False}
    print(json.dumps(result, sort_keys=True, ensure_ascii=True))
    dashboard_ok = (args.target not in DASHBOARD_TARGETS
                    or result.get("dashboard_render_verified") is True)
    return 0 if result["actual_browser_render_verified"] and dashboard_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
