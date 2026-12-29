"""Adversarial, no-network tests for public HF browser runtime evidence."""
from __future__ import annotations

import unittest
from unittest import mock
from types import ModuleType
from pathlib import Path
import json
import tempfile

from scripts import wink_public_runtime_watch as w
from scripts import wink_browser_smoke as smoke

MAIN = "b" * 40
HF = "a" * 40


def transport(sdk="static", reachable=True):
    return {
        "github_main_sha": MAIN,
        "hf_space_revision": HF,
        "hf_sdk": sdk,
        "hf_running_revision": HF,
        "running_revision_matches_hub": True,
        "hf_provider_runtime_stage": "RUNNING",
        "declared_runtime_source_sha": MAIN,
        "static_http_get_statuses": {
            "/index.html": "200" if reachable else "404",
            "/style.css": "200" if reachable else "404",
        },
        "blockers": ["HF_DOCKER_SDK_NOT_DEPLOYED"],
    }


def browser(verified=False):
    return {
        "url": w.STATIC_URL,
        "state": "SOURCE_AND_3D_CLIENT_BOOT_VERIFIED"
                 if verified else "HOLD_CLIENT_BOOT_OR_DATA_UNAVAILABLE",
        "actual_browser_render_verified": verified,
        "http": 200,
        "feed_badge": "STALE SNAPSHOT" if verified else "BOOT",
        "feed_detail": "Dataset historical · producer stale" if verified else "starting...",
        "webgl_draw_calls_before": 512 if verified else 0,
        "webgl_draw_calls_after": 5440 if verified else 0,
        "canvas_pixel_change_observed": verified,
        "navigation_click_active": verified,
        "protocol_panel_rendered": verified,
        "has_webgl": verified,
        "js_exceptions": [],
        "provider_writes": False,
        "training_started": False,
        "independent_scientific_validation": False,
    }


class PublicRuntimeMonitorTests(unittest.TestCase):
    def test_observation_requires_consistent_revisions_around_chromium(self):
        def run(before, after):
            reads = mock.Mock(side_effect=[before, after])

            def render(target):
                self.assertEqual(reads.call_count, 1)
                return browser(True)

            with mock.patch.object(w, "_load", side_effect=[reads, render]):
                result = w.observe()
            self.assertEqual(reads.call_count, 2)
            return result

        first = transport()
        stable = run(first, dict(first))
        self.assertTrue(stable["public_client_boot_verified"])
        self.assertEqual(stable["browser_revision_check"], "SAME_REVISIONS_BEFORE_AND_AFTER")
        for after in ({**first, "github_main_sha": "c" * 40},
                      {**first, "hf_space_revision": "d" * 40},
                      transport("docker"), {}, None, OSError("private diagnostic")):
            with self.subTest(after=after):
                result = run(first, after)
                self.assertFalse(result["public_client_boot_verified"])
                self.assertFalse(result["root_viewer_render_verified"])
                self.assertEqual(result["deployment_observation"], "INCOMPLETE_PUBLIC_OBSERVATION")
                self.assertEqual(result["release_admission"], "HOLD")
                self.assertNotIn("private diagnostic", json.dumps(result))

    def test_docker_runtime_must_be_identifiable_and_stable(self):
        # Stable old code can be observed without authorizing a release.
        a = {**transport("docker"), "declared_runtime_source_sha": "d" * 40}
        self.assertEqual(w._revision_state(a, dict(a)), "SAME_REVISIONS_BEFORE_AND_AFTER")
        for patch in ({"declared_runtime_source_sha": MAIN},
                      {"hf_running_revision": "f" * 40},
                      {"hf_provider_runtime_stage": "BUILDING"},
                      {"running_revision_matches_hub": False},
                      {"hf_running_revision": None},
                      {"declared_runtime_source_sha": ""}):
            with self.subTest(patch=patch):
                self.assertNotEqual(w._revision_state(a, {**a, **patch}), "SAME_REVISIONS_BEFORE_AND_AFTER")
                self.assertNotEqual(w._revision_state({**a, **patch}, a), "SAME_REVISIONS_BEFORE_AND_AFTER")
        different = {**a, "hf_running_revision": "e" * 40}
        self.assertEqual(w._revision_state(different, different), "NOT_RUNNING_AT_HUB_REVISION")

    def test_redirected_browser_reports_observed_origin_not_requested_origin(self):
        # Exercise the actual browser adapter, not a prebuilt evidence dict.
        # No browser installation, network, or page JavaScript is needed.
        for final_url, response_url in (
            ("https://unexpected.example/index.html", "https://unexpected.example/index.html"),
            (smoke.PUBLIC, "https://unexpected.example/index.html"),
        ):
            with self.subTest(final_url=final_url, response_url=response_url):
                api = ModuleType("playwright.sync_api")
                api.TimeoutError = type("PlaywrightTimeoutError", (Exception,), {})
                manager = mock.MagicMock()
                api.sync_playwright = mock.Mock(return_value=manager)
                browser_instance = manager.__enter__.return_value.chromium.launch.return_value
                page = browser_instance.new_page.return_value
                page.url = final_url
                page.goto.return_value.status = 200
                page.goto.return_value.url = response_url
                with mock.patch.dict("sys.modules", {"playwright.sync_api": api}):
                    result = smoke.observe("public")
                self.assertEqual(result["state"], "UNEXPECTED_BROWSER_ORIGIN")
                self.assertEqual(result["url"], final_url)
                self.assertFalse(result["actual_browser_render_verified"])
                page.evaluate.assert_not_called()
                browser_instance.close.assert_called_once()
                self.assertFalse(w.classify(result, transport())["public_client_boot_verified"])

    def test_playwright_specific_error_retains_transport_and_failed_receipt(self):
        error = type("PlaywrightError", (Exception,), {})
        loader = mock.Mock(side_effect=[lambda: transport(),
                                       mock.Mock(side_effect=error("private diagnostic"))])
        with mock.patch.object(w, "_load", loader):
            result = w.observe()
        self.assertEqual(result["deployment_observation"], "INCOMPLETE_PUBLIC_OBSERVATION")
        self.assertEqual(result["github_main_sha"], MAIN)
        self.assertEqual(result["hf_revision"], HF)
        self.assertEqual(result["browser_failure_type"], "PlaywrightError")
        self.assertNotIn("private diagnostic", str(result))
        self.assertEqual(result["release_admission"], "HOLD")

        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "witness.json"
            with mock.patch.object(w, "observe", return_value=result), \
                 mock.patch("sys.argv", ["watch", "--output", str(dest)]), \
                 mock.patch("builtins.print"):
                self.assertEqual(w.main(), 2)
            self.assertEqual(json.loads(dest.read_text())["browser_failure_type"],
                             "PlaywrightError")

    def test_http_200_with_broken_javascript_is_observed_hold_not_green_production(self):
        record = w.classify(browser(), transport())
        self.assertTrue(record["public_static_http_reachable"])
        self.assertEqual(record["browser_badge"], "BOOT")
        self.assertEqual(record["deployment_observation"], "PUBLIC_STATIC_CLIENT_BOOT_HOLD")
        self.assertFalse(record["public_client_boot_verified"])
        self.assertFalse(record["source_byte_parity_independently_verified"])
        self.assertEqual(record["release_admission"], "HOLD")

    def test_genuine_browser_canary_still_never_authorizes_science_or_deployment(self):
        record = w.classify(browser(True), transport())
        self.assertEqual(record["deployment_observation"], "PUBLIC_STATIC_CLIENT_BOOT_OBSERVED")
        self.assertTrue(record["public_client_boot_verified"])
        self.assertEqual(record["browser_webgl_draws_after"], 5440)
        self.assertTrue(record["browser_canvas_pixel_change_observed"])
        self.assertFalse(record["verified_owner_release_approval"])
        self.assertFalse(record["independent_scientific_validation"])
        self.assertFalse(record["gpu_training_active_verified"])
        self.assertFalse(record["source_byte_parity_independently_verified"])
        self.assertEqual(record["release_admission"], "HOLD")

    def test_missing_public_static_http_cannot_pass_even_with_fake_browser_success(self):
        record = w.classify(browser(True), transport(reachable=False))
        self.assertEqual(record["deployment_observation"], "STATIC_HTTP_UNAVAILABLE")
        self.assertFalse(record["public_client_boot_verified"])

    def test_unknown_source_or_browser_is_incomplete_not_known_failure(self):
        for b,t in (({}, {}), ({"state": "BROWSER_UNAVAILABLE"}, transport()),
                    (None, transport()), (browser(), {"hf_sdk": "static"})):
            with self.subTest(browser=b, transport=t):
                record = w.classify(b, t)
                self.assertEqual(record["deployment_observation"],
                                 "INCOMPLETE_PUBLIC_OBSERVATION")
                self.assertEqual(record["release_admission"], "HOLD")

    def test_future_docker_migration_does_not_inherit_static_state(self):
        record = w.classify(browser(True), transport(sdk="docker"))
        self.assertEqual(record["deployment_observation"],
                         "PUBLIC_DOCKER_CLIENT_BOOT_HOLD")
        self.assertFalse(record["public_client_boot_verified"])

    def test_docker_draws_require_its_own_origin_http_and_count(self):
        data = {**browser(True), "url": w.DOCKER_URL,
                "itemized_worm_nodes": 7, "itemized_node_count_verified": True}
        net = {**transport(sdk="docker", reachable=False), "docker_root_http_200": True}
        self.assertFalse(w.classify(data, net)["public_client_boot_verified"])
        url = w.DOCKER_URL + "dashboard/"
        view = dict(verified=True, css_verified=True, heading_visible=True, notice_visible=True,
                    return_link_verified=True, gradient=True, radius="16px", padding="25px",
                    horizontal_overflow_px=0, js_error_count=0, url=url, response_url=url, http=200)
        views = {"desktop": dict(view, width=1440, height=900), "mobile": dict(view, width=390, height=844)}
        data.update(dashboard_url=url, dashboard_render_verified=True, dashboard_viewports=views)
        for patch in ({"url": w.STATIC_URL}, {"padding": "0px"}, {"js_error_count": 1},
                      {"radius": "0px"}, {"notice_visible": False}, {"horizontal_overflow_px": 5}):
            with self.subTest(patch=patch):
                bad_views = {**views, "mobile": {**views["mobile"], **patch}}
                observed = w.classify({**data, "dashboard_viewports": bad_views}, net)
                self.assertTrue(observed["root_viewer_render_verified"])
                self.assertFalse(observed["dashboard_render_verified"])
                self.assertFalse(observed["public_client_boot_verified"])
                reports = observed["dashboard_viewports"]
                self.assertFalse(reports["mobile"]["verified"])
                self.assertEqual(reports["desktop"]["phase"], "complete")
        self.assertEqual(w.classify(data, net)["deployment_observation"],
                         "PUBLIC_DOCKER_CLIENT_BOOT_OBSERVED")
        self.assertFalse(w.classify(data, {**net, "docker_root_http_200": False})["public_client_boot_verified"])
        self.assertFalse(w.classify({**data, "itemized_worm_nodes": None}, net)["public_client_boot_verified"])
        self.assertEqual(w.classify(data, net)["release_admission"], "HOLD")

    def test_dashboard_desktop_and_mobile_failures_reach_artifact_and_log(self):
        data = {**browser(True), "url": w.DOCKER_URL,
                "itemized_worm_nodes": 7, "itemized_node_count_verified": True,
                "dashboard_render_verified": False, "dashboard_viewports": {
                    "desktop": {"phase": "navigation", "http": 503, "verified": False},
                    "mobile": {"phase": "validation", "http": 200, "verified": False,
                               "css_verified": False, "horizontal_overflow_px": 13,
                               "js_error_count": 1},
                }}
        net = {**transport(sdk="docker"), "docker_root_http_200": True}
        loader = mock.Mock(side_effect=[lambda: net, lambda target: data])
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "witness.json"
            with mock.patch.object(w, "_load", loader), \
                 mock.patch("sys.argv", ["watch", "--output", str(dest)]), \
                 mock.patch("builtins.print") as output:
                self.assertEqual(w.main(), 0)
            record = json.loads(dest.read_text())
            self.assertEqual(record, json.loads(output.call_args.args[0]))
        self.assertEqual(record["dashboard_viewports"], {
            "desktop": {"phase": "navigation", "http": 503, "verified": False,
                        "css_verified": None, "horizontal_overflow_px": None,
                        "js_error_count": None},
            "mobile": {"phase": "validation", "http": 200, "verified": False,
                       "css_verified": False, "horizontal_overflow_px": 13,
                       "js_error_count": 1},
        })
        self.assertTrue(record["root_viewer_render_verified"])
        self.assertFalse(record["public_client_boot_verified"])
        self.assertEqual(record["release_admission"], "HOLD")

    def test_dashboard_diagnostics_never_echo_raw_or_malformed_values(self):
        private = "REDACTION_CANARY"
        unsafe = dict(url="https://example.invalid/" + private, response_url=private,
                      reason_type=private, html="<p>" + private + "</p>", telemetry=private,
                      phase=private, http=600, verified=True, css_verified=private,
                      horizontal_overflow_px=True, js_error_count=10**20)
        net = transport(sdk="docker")
        for patch in ({}, {"phase": [private], "http": 200.0,
                           "horizontal_overflow_px": -1, "js_error_count": False}):
            with self.subTest(patch=patch):
                views = {"desktop": {**unsafe, **patch}, "mobile": None, private: unsafe}
                record = w.classify({"dashboard_viewports": views}, net)
                self.assertNotIn(private, json.dumps(record))
                reports = record["dashboard_viewports"]
                self.assertEqual(set(reports), {"desktop", "mobile"})
                self.assertEqual(reports["desktop"], {
                    "phase": "unknown", "http": None, "verified": False,
                    "css_verified": None, "horizontal_overflow_px": None,
                    "js_error_count": None,
                })
                self.assertEqual(reports["mobile"]["phase"], "unavailable")
                self.assertFalse(record["dashboard_render_verified"])
        self.assertIsNone(w.classify(browser(True), transport())["dashboard_viewports"])
        self.assertIsNone(w.classify({}, {})["dashboard_viewports"])

    def test_wrong_browser_origin_or_self_reported_release_pass_is_denied(self):
        for field,value in (("url", "https://evil.example/"),
                            ("state", "HOLD_CLIENT_BOOT_OR_DATA_UNAVAILABLE"),
                            ("http", 404),
                            ("provider_writes", True),
                            ("training_started", True),
                            ("independent_scientific_validation", True),
                            ("has_webgl", False),
                            ("webgl_draw_calls_before", 0),
                            ("webgl_draw_calls_after", 12),
                            ("canvas_pixel_change_observed", False),
                            ("navigation_click_active", False),
                            ("protocol_panel_rendered", False),
                            ("js_exceptions", ["render crashed"]),
                            ("feed_badge", "BOOT"),
                            ("actual_browser_render_verified", False)):
            with self.subTest(field=field):
                b=browser(True)
                b[field]=value
                record=w.classify(b,transport())
                self.assertEqual(record["deployment_observation"],
                                 "PUBLIC_STATIC_CLIENT_BOOT_HOLD")
                self.assertFalse(record["public_client_boot_verified"])

    def test_metadata_only_http_200_does_not_prove_client(self):
        t=transport()
        b={"url":w.STATIC_URL, "http":200, "state":"SOURCE_AND_3D_CLIENT_BOOT_VERIFIED",
           "actual_browser_render_verified":False, "provider_writes":False,
           "training_started":False, "independent_scientific_validation":False}
        result=w.classify(b,t)
        self.assertEqual(result["deployment_observation"], "PUBLIC_STATIC_CLIENT_BOOT_HOLD")


if __name__ == "__main__":
    unittest.main()
