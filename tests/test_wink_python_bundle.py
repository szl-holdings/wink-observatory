"""Committed payload parity and exact single-parent nginx rollback review."""
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("bundler", ROOT / "scripts/wink_python_bundle.py")
wb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wb)


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), "-c", "user.name=Fixture",
                                    "-c", "user.email=fixture@example.invalid", *args]).decode().strip()


def commit(repo, files):
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


class PythonBundleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.hub = self.root / "hub"
        for repo in (self.source, self.hub):
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "config", "core.autocrlf", "false")
        files = {k: (k + "\n").encode() for k in wb.REQUIRED if k != "README.md"}
        files.update({"deploy/hf/README.md": b"python card\n", "frontend/index.html": b"prior\n"})
        self.source_sha = commit(self.source, files)
        self.prior = {"Dockerfile": b"FROM nginx:alpine\n", "index.html": b"prior\n",
                      "README.md": b"nginx\n"}
        self.old = commit(self.hub, self.prior)
        manifest = {"hub_commit": self.old, "git_tree": git(self.hub, "rev-parse", "HEAD^{tree}"),
                    "github_index_source_commit": self.source_sha,
                    "files": {k: {"mode": "100644", "bytes": len(v), "sha256": sha256(v).hexdigest()}
                              for k, v in self.prior.items()}}
        baseline = self.root / "baseline.json"
        baseline.write_text(json.dumps(manifest))
        self.patch = patch.object(wb, "BASELINE", baseline)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_only_committed_bytes_reach_payload_and_existing_output_is_preserved(self):
        (self.source / "backend/api.py").write_text("dirty")
        (self.source / "backend/untracked.pyc").write_bytes(b"local")
        data = wb.bundle(self.source, self.source_sha)
        self.assertEqual(data["backend/api.py"], b"backend/api.py\n")
        self.assertNotIn("backend/untracked.pyc", data)
        self.assertEqual(data["frontend/index.html"], b"prior\n")
        self.assertIn("frontend/vendor/OrbitControls.js", data)
        self.assertEqual(data["README.md"], b"python card\n")
        self.assertEqual(data["SOURCE_REVISION"], (self.source_sha + "\n").encode())
        out = self.root / "dist" / "hf-space"
        wb.materialize(data, out)
        with self.assertRaisesRegex(ValueError, "must be new"):
            wb.materialize(data, out)
        with self.assertRaisesRegex(ValueError, "full Git commit"):
            wb.bundle(self.source, "HEAD")

    def test_projection_and_post_commit_require_exact_parent_and_all_bytes(self):
        projected = wb.rollback_plan(self.source, self.source_sha, self.hub)
        self.assertEqual(projected["state"], "PROJECTED_OVERLAY")
        self.assertEqual(projected["unchanged"], ["index.html"])
        changes = {c["path"]: c for c in projected["changes"]}
        self.assertEqual(changes["Dockerfile"]["action"], "restore")
        self.assertEqual(changes["app.py"]["action"], "remove")
        self.assertFalse(projected["runtime_image_verified"])
        data = wb.bundle(self.source, self.source_sha)
        good = commit(self.hub, data)
        exact = wb.rollback_plan(self.source, self.source_sha, self.hub, good)
        self.assertEqual(exact["state"], "LOCAL_POST_COMMIT_MATCHES")
        self.assertFalse(exact["live_head_verified"])
        self.assertFalse(exact["provider_write"])
        drift = commit(self.hub, {"unrelated.txt": b"new"})
        with self.assertRaisesRegex(ValueError, "parent differs"):
            wb.rollback_plan(self.source, self.source_sha, self.hub, drift)
        git(self.hub, "checkout", "-q", "--detach", self.old)
        wrong = commit(self.hub, {**data, "unrelated.txt": b"new"})
        with self.assertRaisesRegex(ValueError, "tree differs"):
            wb.rollback_plan(self.source, self.source_sha, self.hub, wrong)

    def test_reject_nonplain_blob_and_budget(self):
        sha = commit(self.source, {"backend/lfs": b"version https://git-lfs.github.com/spec/v1\n"})
        with self.assertRaisesRegex(ValueError, "LFS"):
            wb.bundle(self.source, sha)
        with patch.object(wb, "MAX_BLOB", 2), self.assertRaisesRegex(ValueError, "byte budget"):
            wb.bundle(self.source, self.source_sha)

    def test_manual_publish_and_container_smoke_use_the_same_bundle(self):
        for name in ("publish-hf-python.yml", "python-fullstack.yml"):
            workflow = (ROOT / ".github/workflows" / name).read_text()
            self.assertIn('scripts/wink_python_bundle.py build --source-sha "$GITHUB_SHA" --out dist/hf-space', workflow)
            self.assertNotIn("cp -a backend data", workflow)
