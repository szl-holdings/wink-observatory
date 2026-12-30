"""No-network adversarial tests for GitHub/HF/public-WINK release identity."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import unittest

from scripts import wink_release_probe as w


class IndependentReleaseProbeTests(unittest.TestCase):
    GIT = "b" * 40
    SPACE = "a" * 40
    OTHER = "c" * 40

    def fake(self, *, root=200, sdk="docker", stage="RUNNING",
             ready=200, producer="FRESH", build_sha=None, space_sha=None,
             science=True, gone=()):
        gh = {"ref": "refs/heads/main", "object": {"sha": self.GIT, "type": "commit"}}
        hf = {"id": w.SPACE, "private": False, "sha": space_sha or self.SPACE,
              "cardData": {"sdk": sdk}, "runtime": {"stage": stage, "sha": space_sha or self.SPACE}}
        timestamp = datetime.now(timezone.utc).isoformat()
        shared = {"dataset_revision": self.OTHER, "readback_at": timestamp,
                  "source_state": "RECENT_READBACK_CACHE", "producer_telemetry_state": producer}
        results = {
            w.STATIC_URL + "/index.html": w.Readback(200, sha256="1" * 64),
            w.STATIC_URL + "/style.css": w.Readback(200, sha256="2" * 64),
            w.MAIN_URL: w.Readback(200, gh),
            w.SPACE_URL: w.Readback(200, hf),
            w.APP_URL + "/": w.Readback(root),
            w.APP_URL + "/healthz": w.Readback(200, {"process": "SERVING"}),
            w.APP_URL + "/readyz": w.Readback(ready, {**shared, "public_dataset": "READABLE", "scientific_ready": False}),
            w.APP_URL + "/api/v1/build-info": w.Readback(
                200, {"github_repo": w.REPO, "source_authority": "PUBLISHER_DECLARATION_ONLY",
                      "declared_source_revision": build_sha or self.GIT,
                      "independent_runtime_verified": False}),
            w.APP_URL + "/api/v1/observatory": w.Readback(
                200, {**shared, "dataset_id": "SZLHOLDINGS/wink-observatory-data",
                      "source_snapshot_at": timestamp, "source_state": "PUBLIC_DATASET_READBACK"}),
            w.APP_URL + "/api/v1/acceptance-audit": w.Readback(
                200, {"overall_admission": "HOLD", "independent_evaluation_verified": False}
                if science else {"overall_admission": "PASS"}),
        }
        for path, filename in w.ASSETS.items():
            digest = sha256((w.ROOT / "frontend" / filename).read_bytes()).hexdigest()
            results[w.APP_URL + path] = w.Readback(root if path == "/" else 200, sha256=digest)
        results[w.APP_URL + "/dashboard/"] = w.Readback(200)
        for path in w.CONFIGS:
            results[w.APP_URL + path] = w.Readback(200, {"css": w._dashboard_css()})
        for url in gone:
            results[url] = w.Readback(404)
        def lookup(url):
            self.assertIn(url, w.FIXED)
            return copy.deepcopy(results[url])
        return lookup

    def test_snapshot_readback_boundaries(self):
        now = datetime(2026, 12, 30, tzinfo=timezone.utc)
        lookup = self.fake()
        ready = lookup(w.APP_URL + "/readyz").payload
        ev = lookup(w.APP_URL + "/api/v1/observatory").payload
        for capture_us, read_us, valid in (
            (900_000_000, 60_000_000, True),
            (900_000_001, 60_000_000, False),
            (900_000_000, 60_000_001, False),
            (1_000_000, 1_000_000, True),
            (999_999, 1_000_000, False),
            (0, -1, False),
        ):
            with self.subTest(capture_us=capture_us, read_us=read_us):
                read = now - timedelta(microseconds=read_us)
                ready["readback_at"] = ev["readback_at"] = read.isoformat()
                ev["source_snapshot_at"] = (now - timedelta(microseconds=capture_us)).isoformat()
                self.assertIs(w._current_snapshot(ready, ev, now), valid)

    def test_release_requires_both_correct_pins_and_running_child(self):
        pins = dict(expected_main=self.GIT, expected_hub=self.SPACE)
        ok = w.observe(self.fake(), **pins)
        self.assertEqual(ok["deployment_state"], "HTTP_REACHABLE_UNADMITTED")
        self.assertEqual(ok["telemetry_readiness"], "CURRENT_PRODUCER")
        for change in ({"expected_main": self.OTHER}, {"expected_hub": self.OTHER},
                       {"expected_hub": None}):
            with self.subTest(change=change):
                self.assertEqual(w.observe(self.fake(), **{**pins, **change})["deployment_state"], "HOLD")
        for field in ("sha", "runtime"):
            for value in (None, "wrong", self.OTHER):
                with self.subTest(field=field, value=value):
                    lookup = self.fake()

                    def moved(url):
                        obs = lookup(url)
                        if url == w.SPACE_URL:
                            if field == "sha":
                                obs.payload["sha"] = value
                            else:
                                obs.payload["runtime"]["sha"] = value
                        return obs

                    self.assertEqual(w.observe(moved)["deployment_state"], "HOLD")

    def test_error_page_or_missing_css_cannot_pass_on_http_200(self):
        lookup = self.fake()
        for path in (*w.ASSETS, *w.CONFIGS, "/healthz"):
            with self.subTest(route=path):
                def wrong(url):
                    if url == w.APP_URL + path:
                        return w.Readback(200, {"css": ""}, sha256="f" * 64)
                    return lookup(url)
                self.assertEqual(w.observe(wrong)["deployment_state"], "HOLD")
        self.assertEqual(w.observe(self.fake(gone=(w.APP_URL + "/dashboard/",)))["deployment_state"], "HOLD")

    def test_round_trip_readback_requires_one_fresh_revision_and_timestamp(self):
        lookup = self.fake()
        for path, field, value in (
            ("/readyz", "readback_at", None), ("/readyz", "dataset_revision", self.SPACE),
            ("/readyz", "source_state", "STALE_LAST_SUCCESS"),
            ("/readyz", "public_dataset", "UNAVAILABLE"),
            ("/readyz", "producer_telemetry_state", "STALE"),
            ("/api/v1/observatory", "source_snapshot_at", "2001-01-01T00:00:00Z"),
            ("/api/v1/observatory", "source_snapshot_at", "2099-01-01T00:00:00Z"),
            ("/api/v1/observatory", "source_snapshot_at", "invalid"),
            ("/api/v1/observatory", "dataset_id", "other"),
        ):
            with self.subTest(field=field, value=value):
                def mixed(url):
                    result = lookup(url)
                    if url == w.APP_URL + path:
                        result.payload[field] = value
                    return result
                report = w.observe(mixed)
                self.assertEqual(report["telemetry_readiness"], "STALE_OR_UNAVAILABLE")
                self.assertIsNone(report["matched_dataset_revision"])
                self.assertIn("DATASET_READBACK_NOT_CONFIRMED", report["blockers"])

    def test_actual_successful_transport_still_not_production_admission(self):
        result = w.observe(self.fake())
        self.assertEqual(result["github_main_sha"], self.GIT)
        self.assertEqual(result["hf_space_revision"], self.SPACE)
        self.assertEqual(result["deployment_state"], "HTTP_REACHABLE_UNADMITTED")
        self.assertEqual(result["release_admission"], "HOLD")
        self.assertEqual(result["scientific_admission"], "HOLD")
        self.assertTrue(result["declared_source_matches_current_main"])
        self.assertFalse(result["source_byte_parity_independently_verified"])
        self.assertFalse(result["independent_runtime_verified"])
        self.assertFalse(result["owner_countersignatures_verified"])

    def test_correct_static_frontend_is_public_even_when_docker_origin_404(self):
        result = w.observe(self.fake(root=404, sdk="static", ready=404))
        self.assertEqual(result["static_site_origin"], w.STATIC_URL)
        self.assertEqual(result["static_http_get_statuses"]["/index.html"], "200")
        self.assertEqual(result["static_http_get_statuses"]["/style.css"], "200")
        self.assertTrue(result["static_frontend_reachable"])
        self.assertFalse(result["static_client_render_verified"])
        self.assertEqual(result["static_client_boot_state"], "NOT_ESTABLISHED_BY_HTTP_GET")
        self.assertEqual(result["static_frontend_state"], "PUBLIC_STATIC_UI_REACHABLE")
        self.assertEqual(result["static_served_index_sha256"], "1" * 64)
        self.assertFalse(result["static_source_byte_parity_independently_verified"])
        self.assertEqual(result["http_get_statuses"]["/"], "404")  # Docker-form host
        self.assertIn("PYTHON_DOCKER_ROOT_NOT_HTTP_200", result["blockers"])
        self.assertNotIn("STATIC_FRONTEND_NOT_REACHABLE", result["blockers"])
        self.assertIn("HF_DOCKER_SDK_NOT_DEPLOYED", result["blockers"])
        self.assertEqual(result["deployment_state"], "HOLD")
        self.assertEqual(result["release_admission"], "HOLD")

    def test_static_html_missing_refuses_frontend_reachability(self):
        result = w.observe(self.fake(
            sdk="static", root=404, ready=404,
            gone=(w.STATIC_URL + "/index.html",)))
        self.assertFalse(result["static_frontend_reachable"])
        self.assertEqual(result["static_frontend_state"], "STATIC_UI_NOT_CONFIRMED")
        self.assertIn("STATIC_FRONTEND_NOT_REACHABLE", result["blockers"])

    def test_docker_form_runtime_does_not_inherit_static_site_readiness(self):
        result = w.observe(self.fake(sdk="docker"))
        self.assertFalse(result["static_frontend_reachable"])
        self.assertEqual(result["static_frontend_state"], "NOT_APPLICABLE_TO_DOCKER")
        self.assertEqual(result["deployment_state"], "HTTP_REACHABLE_UNADMITTED")

    def test_main_mismatch_cannot_be_recast_as_green_pr_head(self):
        result = w.observe(self.fake(build_sha=self.OTHER))
        self.assertFalse(result["declared_source_matches_current_main"])
        self.assertIn("DEPLOYED_BUILD_SOURCE_NOT_EQUAL_MAIN", result["blockers"])
        self.assertEqual(result["deployment_state"], "HOLD")

    def test_hf_revision_and_service_source_are_different_identities(self):
        result = w.observe(self.fake(space_sha=self.OTHER))
        self.assertEqual(result["hf_space_revision"], self.OTHER)
        self.assertEqual(result["github_main_sha"], self.GIT)
        self.assertTrue(result["declared_source_matches_current_main"])
        self.assertFalse(result["source_byte_parity_independently_verified"])

    def test_healthy_app_cannot_make_stale_producer_fresh(self):
        result = w.observe(self.fake(producer="STALE", ready=503))
        self.assertEqual(result["http_get_statuses"]["/"], "200")
        self.assertEqual(result["producer_telemetry_state"], "STALE")
        self.assertIn("UPSTREAM_PRODUCER_NOT_FRESH", result["blockers"])
        self.assertEqual(result["telemetry_readiness"], "STALE_OR_UNAVAILABLE")
        # The Python UI is still publicly routable even when science data are stale.
        self.assertEqual(result["deployment_state"], "HTTP_REACHABLE_UNADMITTED")
        self.assertEqual(result["release_admission"], "HOLD")

    def test_no_scientific_audit_is_not_a_qualified_model(self):
        result = w.observe(self.fake(science=False))
        self.assertFalse(result["scientific_acceptance_report_present"])
        self.assertIn("SCIENTIFIC_GATE_REPORT_UNAVAILABLE", result["blockers"])
        self.assertEqual(result["scientific_admission"], "HOLD")

    def test_unknown_http_is_distinct_from_404(self):
        lookup = self.fake()
        def unavailable(url):
            if url == w.APP_URL + "/":
                return w.Readback(None)
            return lookup(url)
        result = w.observe(unavailable)
        self.assertEqual(result["http_get_statuses"]["/"], "UNAVAILABLE")
        self.assertEqual(result["deployment_state"], "HOLD")

    def test_private_hf_space_is_unavailable_not_current(self):
        lookup = self.fake()
        def private(url):
            if url == w.SPACE_URL:
                return w.Readback(200, {"id": w.SPACE, "private": True, "sha": self.SPACE})
            return lookup(url)
        result = w.observe(private)
        self.assertIsNone(result["hf_space_revision"])
        self.assertIn("HF_SPACE_REVISION_UNAVAILABLE", result["blockers"])

    def test_missing_main_or_malformed_sha_fails_closed(self):
        lookup = self.fake()
        def not_main(url):
            if url == w.MAIN_URL:
                return w.Readback(200, {"ref": "refs/heads/feature",
                                        "object": {"sha": self.GIT}})
            return lookup(url)
        result = w.observe(not_main)
        self.assertIsNone(result["github_main_sha"])
        self.assertEqual(result["release_admission"], "HOLD")

    def test_public_http_allowlist_refuses_arbitrary_private_urls(self):
        with self.assertRaises(w.Unavailable):
            w.get("http://127.0.0.1:8080/secret")
        with self.assertRaises(w.Unavailable):
            w.get("https://huggingface.co/api/whoami-v2")
        with self.assertRaises(w.Unavailable):
            w.get(w.APP_URL + "/admin")
        with self.assertRaises(w.Unavailable):
            w.get(w.STATIC_URL + "/admin")

    def test_secret_shape_or_duplicate_keys_cannot_be_accepted(self):
        with self.assertRaises(w.Unavailable):
            json.loads('{"state":"CURRENT","state":"HOLD"}',
                       object_pairs_hook=w._pairs)
        with self.assertRaises(w.Unavailable):
            json.loads('{"number":NaN}', parse_constant=w._nonfinite)

    def test_identities_and_state_are_json_serializable(self):
        result = w.observe(self.fake())
        value = json.loads(json.dumps(result))
        self.assertEqual(value["schema"], "wink.deployment-independent-readback/v1")
        self.assertEqual(value["owner_countersignatures_verified"], False)


if __name__ == "__main__":
    unittest.main()
