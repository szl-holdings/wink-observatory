"""Read-only compute status URL parsing; no provider requests."""
import os
import unittest
from unittest.mock import patch

from backend.admission import compute_status


class ComputeStatusURLTests(unittest.TestCase):
    def test_malformed_authorities_fail_closed(self):
        for url in (
            "https://test.a-11-oy.com:invalid/api/status",
            "https://test.a-11-oy.com:65536/api/status",
            "https://[broken/api/status",
        ):
            with self.subTest(url=url), patch.dict(os.environ, {
                "WINK_COMPUTE_STATUS_URL": url,
                "WINK_COMPUTE_TRUSTED_HOST": "test.a-11-oy.com",
                "WINK_BRIDGE_PUBLIC_RECEIPTS": "0",
            }):
                self.assertEqual(compute_status(), {
                    "state": "CONFIG_REJECTED", "verified_runtime": False,
                    "gpu_job_launched": False, "source": None,
                })

    def test_valid_authorities_still_require_owner_review(self):
        for port in ("", ":443"):
            url = "https://test.a-11-oy.com" + port + "/api/status"
            with self.subTest(port=port), patch.dict(os.environ, {
                "WINK_COMPUTE_STATUS_URL": url,
                "WINK_COMPUTE_TRUSTED_HOST": "test.a-11-oy.com",
                "WINK_BRIDGE_PUBLIC_RECEIPTS": "0",
            }):
                result = compute_status()
                self.assertEqual(result["state"], "OWNER_ADAPTER_REVIEW_REQUIRED")
                self.assertFalse(result["verified_runtime"])
                self.assertFalse(result["gpu_job_launched"])
                self.assertEqual(result["source"], url)
