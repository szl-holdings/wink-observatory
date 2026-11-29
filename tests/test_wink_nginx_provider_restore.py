from pathlib import Path
from runpy import run_path
import unittest

ROOT = Path(__file__).resolve().parents[1]
module = run_path(str(ROOT / "scripts/restore_wink_nginx.py"))


class NginxRestoreContract(unittest.TestCase):
    def test_only_changed_prior_bytes_and_new_overlay_paths_become_operations(self):
        plan = {"changes": [{"path": "Dockerfile", "action": "restore"},
                            {"path": "app.py", "action": "remove"}]}
        source = {"Dockerfile": b"nginx", "index.html": b"preserve"}
        add = lambda **kw: ("add", kw)
        remove = lambda **kw: ("delete", kw)
        self.assertEqual(module["restore_operations"](plan, source, add, remove),
                         [("add", {"path_in_repo": "Dockerfile", "path_or_fileobj": b"nginx"}),
                          ("delete", {"path_in_repo": "app.py"})])
        with self.assertRaises(ValueError):
            module["restore_operations"]({"changes": [{"path": "Dockerfile", "action": "remove"}]},
                                         source, add, remove)

    def test_both_writers_require_the_same_protected_serialized_environment(self):
        root = ROOT / ".github/workflows"
        for name in ("publish-hf-python.yml", "restore-hf-nginx.yml"):
            text = (root / name).read_text()
            for condition in ("group: wink-hf-single-writer", "name: hf-wink-production",
                              "github.ref == 'refs/heads/main'", "workflow_dispatch:", "cancel-in-progress: false"):
                self.assertIn(condition, text)
            self.assertNotIn("  schedule:", text)
        restore = (root / "restore-hf-nginx.yml").read_text()
        self.assertLess(restore.index("--observed-post"), restore.index("scripts/restore_wink_nginx.py"))
        self.assertIn('rev-parse "$result^{tree}"', restore)
        self.assertIn("inputs.reviewed_restore", restore)
