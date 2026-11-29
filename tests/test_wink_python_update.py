"""Regression tests for updating an existing Python Space and restoring its complete source."""
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

MODULE = run_path(str(Path(__file__).resolve().parents[1] / "scripts/wink_python_update.py"))


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(repo, files):
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


class PythonUpdateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source, self.hub = self.root / "source", self.root / "hub"
        for repo in (self.source, self.hub):
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "test@example.invalid")
            git(repo, "config", "core.autocrlf", "false")
        git(self.source, "remote", "add", "origin", str(self.source))
        core = {name: b"original\n" for name in MODULE["CORE"]}
        self.source_old = commit(self.source, core)
        self.source_new = commit(self.source, {"app.py": b"updated\n"})
        self.prior_files = {**core, "SOURCE_REVISION": (self.source_old + "\n").encode(),
                            ".gitattributes": b"old metadata\n", "older.html": b"keep\n"}
        self.prior = commit(self.hub, self.prior_files)
        overlay = {"app.py": b"updated\n", "ui/scene.js": b"new asset\n",
                   "SOURCE_REVISION": (self.source_new + "\n").encode()}
        self.child = commit(self.hub, overlay)
        # Isolate this restore contract from the separately tested evolving bundle builder.
        mock = patch.dict(MODULE["pack"], {"bundle": lambda source, revision: overlay})
        mock.start()
        self.addCleanup(mock.stop)

    def review(self, child=None):
        return MODULE["review"](self.source, self.source_new, self.hub, self.prior, child)

    def test_complete_archive_and_inverse(self):
        prior, plan = self.review(self.child)
        self.assertEqual(prior, self.prior_files)
        dest = self.root / "recovery"
        MODULE["archive_prior"](dest, prior, plan)
        with ZipFile(dest / "prior.zip") as saved:
            self.assertEqual({name: saved.read(name) for name in saved.namelist()}, prior)
        changes = {item["path"]: item["action"] for item in plan["changes"]}
        self.assertEqual(changes, {"app.py": "restore", "SOURCE_REVISION": "restore",
                                   "ui/scene.js": "remove"})
        self.assertEqual(plan["prior_tree"], git(self.hub, "rev-parse", self.prior + "^{tree}"))

    def test_wrong_parent_or_interleaved_change_fails(self):
        unrelated = commit(self.hub, {"interleaved": b"do not erase"})
        with self.assertRaisesRegex(ValueError, "only Hub parent"):
            self.review(unrelated)
        git(self.hub, "reset", "--hard", self.prior)
        contents = MODULE["pack"]["bundle"](self.source, self.source_new)
        injected = commit(self.hub, {**contents, "interleaved": b"do not erase"})
        with self.assertRaisesRegex(ValueError, "exact authorized overlay"):
            self.review(injected)
        with self.assertRaisesRegex(ValueError, "differs from protected source"):
            MODULE["prove_prior"](self.source, self.source_new, {**self.prior_files, "app.py": b"drift"})

    def test_rollback_refuses_moved_head_and_honors_parent_lease(self):
        published = "b" * 40
        info = SimpleNamespace(id=MODULE["SPACE"], private=False, sdk="docker", sha=self.prior)
        calls = []
        def apply(**kwargs):
            calls.append(kwargs)
            info.sha = published
            return SimpleNamespace(oid=published)
        api = SimpleNamespace(space_info=lambda space: info, create_commit=apply)
        restore = lambda: MODULE["execute_restore"](self.source, self.source_new, self.hub,
                                                    self.prior, self.child, api, dict, dict)
        with self.assertRaisesRegex(ValueError, "current revision differs"):
            restore()
        self.assertFalse(calls)
        info.sha = self.child
        self.assertEqual(restore(), published)
        self.assertEqual(calls[0]["parent_commit"], self.child)
        self.assertEqual({op["path_in_repo"] for op in calls[0]["operations"]},
                         {"app.py", "SOURCE_REVISION", "ui/scene.js"})
