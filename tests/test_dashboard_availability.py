"""Offline dashboard deadline/atomicity regressions. No external HTTP calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import copy
import importlib
import importlib.util
import sys
import socket
import threading
import time
import unittest
from unittest.mock import patch

from backend import live_data as live


class Availability(unittest.TestCase):
    def setUp(self):
        self.wait_worker()
        live._cache.clear()
        self.docs = live.mirror()["docs"]
        self.docs["fleet"]["captured_at"] = datetime.now(timezone.utc).isoformat()

    def tearDown(self):
        self.wait_worker()
        live._cache.clear()

    def wait_worker(self):
        if live._flight is not None:
            self.assertTrue(live._flight.done.wait(3))

    def source(self, rev="a", delay=0, fail=None):
        sha = rev * 40
        def getter(url, *, deadline):
            if delay:
                time.sleep(delay)
            live.remaining(deadline)
            if url.endswith("/api/datasets/" + live.DATASET):
                return {"sha": sha, "id": live.DATASET, "private": False}
            for key, path in live.FILES.items():
                if url.endswith("/raw/" + sha + "/" + path):
                    if fail == key:
                        raise live.SourceUnavailable("SYNTHETIC_FAILURE")
                    return copy.deepcopy(self.docs[key])
            self.fail(url)
        return getter

    def test_shared_budget_and_late_result_no_publication(self):
        with patch.object(live, "REFRESH_BUDGET", .22), patch.object(
            live, "get_json", side_effect=self.source(delay=.06)
        ) as getter:
            t = time.monotonic()
            result = live.snapshot()
            self.assertLess(time.monotonic() - t, .55)
            self.assertFalse(live.fresh(result))
            self.wait_worker()
            self.assertLess(getter.call_count, 7)
            self.assertFalse(live._cache)

    def test_failure_preserves_entire_old_bundle(self):
        with patch.object(live, "get_json", side_effect=self.source()):
            old = live.snapshot()
        self.docs["fleet"]["totals"]["active"] = 1
        with patch.object(live, "get_json", side_effect=self.source("b", fail="bench")):
            result = live.snapshot(force=True)
        self.assertEqual(result["source_state"], "STALE_LAST_SUCCESS")
        self.assertEqual(result["dataset_revision"], old["dataset_revision"])
        self.assertEqual(result["docs"], old["docs"])
        self.assertEqual(result["retrieved_at"], old["retrieved_at"])

    def test_completion_clock_and_copy(self):
        with patch.object(live, "get_json", side_effect=self.source(delay=.04)):
            result = live.snapshot()
        result["docs"]["fleet"]["totals"]["groups"] = -1
        cached = live.snapshot()
        self.assertEqual(cached["source_state"], "RECENT_READBACK_CACHE")
        self.assertLess(cached["cache_age_seconds"], .2)
        self.assertGreaterEqual(cached["docs"]["fleet"]["totals"]["groups"], 0)

    def test_stalled_resolver_single_flight_then_late_success_rejected(self):
        entered = threading.Event()
        release = threading.Event()
        def late(*, deadline):
            entered.set()
            release.wait(2)
            return {"source_state": "PUBLIC_DATASET_READBACK", "dataset_revision": "c"*40}
        with patch.object(live, "REFRESH_BUDGET", .15), patch.object(live, "fetch_public", side_effect=late) as fetch:
            try:
                self.assertFalse(live.fresh(live.snapshot()))
                self.assertTrue(entered.is_set())
                self.assertFalse(live.fresh(live.snapshot(force=True)))
                self.assertEqual(fetch.call_count, 1)
            finally:
                release.set()
                self.wait_worker()
        self.assertFalse(live._cache)

    def test_header_and_body_trickle(self):
        for prefix, tail in [(b"HTTP/1.1 200 OK\\r\\n", b"Content-Length: 2\\r\\n\\r\\n{}"),
                             (b"HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\n", b"{}")]:
            with self.subTest(prefix=prefix):
                left, right = socket.socketpair()
                def trickle():
                    with right:
                        try:
                            right.sendall(prefix)
                            for byte in tail:
                                time.sleep(.13)
                                right.sendall(bytes([byte]))
                        except OSError:
                            pass
                worker = threading.Thread(target=trickle)
                worker.start()
                try:
                    with patch.object(live, "connect_tls", return_value=left):
                        t = time.monotonic()
                        with self.assertRaises(live.SourceUnavailable):
                            live.get_json("https://huggingface.co/api/datasets/" + live.DATASET, deadline=t+.18)
                        self.assertLess(time.monotonic()-t, .5)
                finally:
                    left.close()
                    worker.join(2)

    def test_unavailable_counts_not_zero(self):
        self.assertIsNone(live.summary(live.unavailable())["witness_records"])
        self.assertEqual(live.summary(live.mirror())["witness_records"], 0)


class DashboardRoutes(unittest.TestCase):
    tearDown = Availability.tearDown
    wait_worker = Availability.wait_worker
    source = Availability.source

    def setUp(self):
        # Actual FastAPI routes, full app with Gradio in dependency-locked CI.
        if not all(name in sys.modules or importlib.util.find_spec(name) is not None
                   for name in ("fastapi", "gradio")):
            self.skipTest("full ASGI dependencies absent; python-service CI runs this test")
        Availability.setUp(self)

    def test_mounted_and_legacy_dashboard_keep_custom_styles(self):
        from fastapi.testclient import TestClient
        from backend.api import app
        from backend.ui import CSS

        self.assertIn(".hero", CSS)
        with TestClient(app) as client:
            for path in ("/dashboard/config", "/config"):
                with self.subTest(path=path):
                    response = client.get(path, follow_redirects=False)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["css"].strip(), CSS.strip())

    def test_concurrent_cold_routes_and_stale_503(self):
        from fastapi.testclient import TestClient
        api = importlib.import_module("backend.api")
        with patch.object(live, "get_json", side_effect=self.source(delay=.02)) as getter:
            barrier = threading.Barrier(2)
            with TestClient(api.app) as client:
                def request(path):
                    barrier.wait(2)
                    return client.get(path)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    obs, ready = pool.map(request, ["/api/v1/observatory", "/readyz"])
            self.assertEqual(getter.call_count, 7)
            self.assertEqual(obs.status_code, 200)
            self.assertEqual(ready.status_code, 200)
            self.assertEqual(obs.json()["dataset_revision"], ready.json()["dataset_revision"])
            self.assertEqual(obs.json()["readback_at"], ready.json()["readback_at"])
            self.assertFalse(ready.json()["scientific_ready"])
        with patch.object(live, "TTL", 0), patch.object(
            live, "get_json", side_effect=self.source("b", fail="heldout")
        ):
            with TestClient(api.app) as client:
                ready = client.get("/readyz")
                obs = client.get("/api/v1/observatory")
            self.assertEqual(ready.status_code, 503)
            self.assertEqual(obs.json()["dataset_revision"], "a"*40)
            self.assertEqual(obs.json()["source_state"], "STALE_LAST_SUCCESS")
            self.assertFalse(ready.json()["scientific_ready"])
            self.assertEqual(ready.json()["producer_telemetry_state"], "FRESH")
        live._cache.clear()
        with patch.object(live, "REFRESH_BUDGET", .15), patch.object(
            live, "get_json", side_effect=self.source(delay=.1)
        ):
            with TestClient(api.app) as client:
                ready = client.get("/readyz")
            self.assertEqual(ready.status_code, 503)
            self.assertIsNone(ready.json()["dataset_revision"])
            self.assertFalse(ready.json()["scientific_ready"])
            self.assertEqual(ready.headers.get("retry-after"), "1")

        with patch.object(live, "TTL", 0), patch.object(
            live, "get_json", side_effect=self.source("b", fail="heldout")
        ):
            with TestClient(api.app) as client:
                ready = client.get("/readyz")
                self.assertEqual(ready.headers.get("retry-after"), "1")
                obs = client.get("/api/v1/observatory")
                self.assertIsNone(obs.headers.get("retry-after"))


if __name__ == "__main__":
    unittest.main()
