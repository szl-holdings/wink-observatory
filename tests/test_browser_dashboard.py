"""Offline Chromium adapter regressions for the mounted Gradio dashboard."""
import unittest
from unittest.mock import MagicMock, patch

from scripts import wink_browser_smoke as smoke


class DashboardBrowserTests(unittest.TestCase):
    def setUp(self):
        self.root = smoke.TARGETS["docker"]
        self.url = self.root + "dashboard/"
        self.browser = MagicMock()
        context = self.browser.new_context.return_value.__enter__.return_value
        self.page = context.new_page.return_value
        self.page.url = self.page.goto.return_value.url = self.url
        self.page.goto.return_value.status = 200
        self.hero = self.page.locator.return_value
        self.hero.evaluate.return_value = {
            "gradient": True, "radius": "16px", "padding": "25px", "horizontal_overflow_px": 0,
        }
        self.hero.get_by_text.return_value.is_visible.return_value = True
        self.hero.get_by_role.return_value.is_visible.return_value = True
        self.hero.get_by_role.return_value.evaluate.return_value = self.root

    def view(self):
        return smoke._dashboard_viewport(self.browser, self.root, 390, 844)

    def test_both_sizes_must_render_with_css(self):
        layout = self.hero.evaluate.return_value
        self.hero.evaluate.side_effect = [layout, {**layout, "gradient": False}]
        result = smoke._dashboard(self.browser, "docker")
        self.assertEqual(result["dashboard_url"], self.url)
        views = result["dashboard_viewports"]
        self.assertEqual([(v["width"], v["height"]) for v in views.values()],
                         [(1440, 900), (390, 844)])
        self.assertTrue(views["desktop"]["verified"])
        self.assertFalse(views["mobile"]["css_verified"])
        self.assertFalse(result["dashboard_render_verified"])

    def test_each_banner_check_can_fail_with_http_200(self):
        for field, value in (("radius", "0px"), ("padding", "0px"),
                             ("horizontal_overflow_px", 1)):
            with self.subTest(field=field), patch.dict(self.hero.evaluate.return_value, {field: value}):
                self.assertFalse(self.view()["verified"])
        self.hero.get_by_text.return_value.is_visible.return_value = False
        self.assertFalse(self.view()["verified"])
        self.hero.get_by_text.return_value.is_visible.return_value = True
        self.hero.get_by_role.return_value.evaluate.return_value = self.url
        self.assertFalse(self.view()["verified"])
        self.hero.get_by_role.return_value.evaluate.return_value = self.root
        self.page.on.side_effect = lambda event, listener: listener(RuntimeError())
        self.assertFalse(self.view()["verified"])

    def test_wrong_origin_and_failed_navigation_do_not_claim_a_render(self):
        self.page.goto.return_value.url = "https://unexpected.example/"
        self.assertFalse(self.view()["verified"])
        self.page.goto.return_value.url = self.url
        self.page.url = self.root
        self.assertFalse(self.view()["verified"])
        self.hero.evaluate.assert_not_called()
        self.page.goto.side_effect = TimeoutError("private diagnostic")
        failed = self.view()
        self.assertFalse(failed["verified"])
        self.assertEqual(failed["reason_type"], "TimeoutError")
        self.assertNotIn("private diagnostic", str(failed))

    def test_slow_banner_uses_one_deadline_without_waiting_for_page_load(self):
        with patch.object(smoke, "monotonic", side_effect=range(20)):
            self.assertTrue(self.view()["verified"])
        self.page.wait_for_load_state.assert_not_called()
        self.page.wait_for_timeout.assert_not_called()
        self.hero.wait_for.assert_called_once_with(state="visible", timeout=43000)
        self.page.wait_for_function.assert_called_once_with(
            smoke.DASHBOARD_LAYOUT_READY, timeout=39000)
        self.assertLess(self.hero.evaluate.call_args.kwargs["timeout"], 39000)

    def test_deadline_exhaustion_never_passes_zero_timeout_to_playwright(self):
        with patch.object(smoke, "monotonic", side_effect=[0, 1, 45]):
            failed = self.view()
        self.assertFalse(failed["verified"])
        self.assertEqual(failed["phase"], "banner")
        self.assertEqual(failed["reason_type"], "TimeoutError")
        self.hero.wait_for.assert_not_called()

    def test_unavailable_page_and_layout_timeout_record_failure_phase(self):
        self.page.goto.return_value.status = 503
        failed = self.view()
        self.assertFalse(failed["verified"])
        self.assertEqual(failed["phase"], "navigation")
        self.assertEqual(failed["http"], 503)
        self.page.goto.return_value.status = 200
        self.page.wait_for_function.side_effect = TimeoutError("private diagnostic")
        failed = self.view()
        self.assertFalse(failed["verified"])
        self.assertEqual(failed["phase"], "fonts_and_layout")
        self.assertEqual(failed["reason_type"], "TimeoutError")
        self.assertNotIn("private diagnostic", str(failed))
        self.hero.evaluate.assert_not_called()

    def test_cli_requires_both_results_only_for_python_targets(self):
        root = {"actual_browser_render_verified": True}
        for target in ("local", "public", "container", "docker"):
            required = target in {"container", "docker"}
            for result, expected in (
                (root, 2 if required else 0),
                ({**root, "dashboard_render_verified": False}, 2 if required else 0),
                ({**root, "dashboard_render_verified": True}, 0),
                ({"actual_browser_render_verified": False, "dashboard_render_verified": True}, 2),
            ):
                with self.subTest(target=target, result=result), \
                        patch.object(smoke, "observe", return_value=result), \
                        patch("sys.argv", ["smoke", "--target", target]), patch("builtins.print"):
                    self.assertEqual(smoke.main(), expected)


if __name__ == "__main__":
    unittest.main()
