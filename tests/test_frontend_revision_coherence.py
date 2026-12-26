"""Frontend revision coherence and public readiness pairing.

Pure helper checks run in Node against the functions embedded in
frontend/index.html. Route checks use the FastAPI app with the public
snapshot mocked, so no provider network is required.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
CASES = ROOT / "tests" / "frontend_revision_coherence_cases.js"


def helper_source() -> str:
    start = HTML.index("// BEGIN revision-coherence")
    end = HTML.index("// END revision-coherence")
    return HTML[start:end]


class FrontendRevisionCoherenceTests(unittest.TestCase):
    def test_helper_pairing_cases(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not installed")
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "helper.js"
            helper.write_text(helper_source(), encoding="utf-8")
            result = subprocess.run(
                [node, str(CASES), str(helper)],
                text=True, encoding="utf-8", capture_output=True, timeout=20, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("coherence helper cases passed", result.stdout)


    def test_runtime_reread_is_bounded_and_503_is_degraded(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js not installed")
        result = subprocess.run(
            [node, str(ROOT / "tests" / "frontend_runtime_coherence_cases.js"), str(ROOT / "frontend" / "index.html")],
            text=True, encoding="utf-8", capture_output=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("runtime coherence cases passed", result.stdout)

    def test_frontend_bounds_reread_and_treats_503_explicitly(self):
        self.assertIn("rereads === 0", HTML)
        self.assertIn("Not ready / degraded (HTTP 503)", HTML)
        self.assertEqual(HTML.count("setInterval(checkRuntime"), 1)
        self.assertIn("Unknown / unavailable", HTML)
        self.assertIn('id="noWebglFallback"', HTML)
        self.assertIn("Skip to evidence and sources", HTML)
        self.assertIn("prefers-reduced-motion", HTML)
        self.assertIn("ArrowRight", HTML)
        self.assertIn("max-width:820px", HTML)

    def test_no_webgl_fallback_is_revealed_by_graphics_failure(self):
        start = HTML.index("function graphicsFailure(message)")
        body = HTML[start:start + 700]
        self.assertIn("noWebglFallback", body)
        self.assertIn("fallback.hidden = false", body)


class ReadinessRouteCoherenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from fastapi.testclient import TestClient
            from backend.api import app
        except Exception as exc:  # dependency-free CI skips ASGI checks
            raise unittest.SkipTest(f"FastAPI unavailable: {exc}")
        cls.TestClient = TestClient
        cls.app = app

    def public(self, revision="a", retrieved="2026-12-26T14:28:34.123456+00:00"):
        from datetime import datetime, timezone
        from backend import live_data
        snap = dict(live_data.mirror())
        snap["source_state"] = "PUBLIC_DATASET_READBACK"
        snap["source_kind"] = "PUBLIC_REPOSITORY"
        snap["dataset_revision"] = revision * 40
        snap["retrieved_at"] = retrieved
        snap["docs"] = json.loads(json.dumps(snap["docs"]))
        snap["docs"]["fleet"]["captured_at"] = datetime.now(timezone.utc).isoformat()
        return snap

    def test_paired_routes_share_revision_and_readback_token(self):
        snap = self.public()
        with patch("backend.api.snapshot", return_value=snap):
            client = self.TestClient(self.app)
            ready = client.get("/readyz")
            observed = client.get("/api/v1/observatory")
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(observed.status_code, 200)
        self.assertEqual(ready.json()["dataset_revision"], observed.json()["dataset_revision"])
        self.assertEqual(ready.json()["readback_at"], observed.json()["readback_at"])
        self.assertIs(ready.json()["scientific_ready"], False)
        self.assertEqual(observed.json()["witness_records"], 0)
        for key in ("protocol_digest", "heldout_digest", "bench_digest"):
            self.assertRegex(observed.json()[key], r"^[a-f0-9]{64}$")
        self.assertNotEqual(observed.json()["protocol_digest"], observed.json()["dataset_revision"])
        self.assertEqual(observed.json()["witness_series_status"], "NOT_STARTED")

    def test_unavailable_witness_is_null_and_readyz_is_503(self):
        from backend import live_data
        with patch("backend.api.snapshot", return_value=live_data.unavailable()):
            client = self.TestClient(self.app)
            ready = client.get("/readyz")
            observed = client.get("/api/v1/observatory")
        self.assertEqual(ready.status_code, 503)
        self.assertIs(ready.json()["scientific_ready"], False)
        self.assertIsNone(observed.json()["witness_records"])
        self.assertIsNone(observed.json()["protocol_digest"])

    def test_stale_source_readyz_is_503_even_when_revision_present(self):
        snap = self.public()
        snap["source_state"] = "STALE_LAST_SUCCESS"
        with patch("backend.api.snapshot", return_value=snap):
            client = self.TestClient(self.app)
            ready = client.get("/readyz")
        self.assertEqual(ready.status_code, 503)
        self.assertIs(ready.json()["scientific_ready"], False)
        self.assertEqual(ready.json()["dataset_revision"], "a" * 40)


if __name__ == "__main__":
    unittest.main()
