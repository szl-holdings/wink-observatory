#!/usr/bin/env python3
"""Build the Python Space payload from Git blobs and rehearse its nginx rollback."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from runpy import run_path
import subprocess
import tempfile

from zipfile import ZipFile

nginx = run_path(str(Path(__file__).with_name("wink_nginx_rollback.py").resolve()))
git = nginx["git"]
BASELINE = nginx["BASELINE"]
PACKAGE_PATHS = ("backend", "data", "frontend", "app.py", "Dockerfile", "requirements.txt",
                 "deploy/hf/README.md")
REQUIRED = {"backend/api.py", "data/protocol/status.json", "app.py", "Dockerfile",
            "requirements.txt", "README.md", "frontend/index.html",
            "frontend/vendor/three.module.min.js", "frontend/vendor/OrbitControls.js",
            "frontend/vendor/LICENSE.three"}
MAX_FILES = 256
MAX_BLOB = 8 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
WINK_MIT_LICENSE_SHA256 = "7f78d3c2a5bb60cae73cba55f599aa05554b896a532ee1411ee8883cff13d761"
A11OY_APACHE_NOTICE_SHA256 = {
    "frontend/vendor/LICENSE.a11oy-apache": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    "frontend/vendor/NOTICE.a11oy-holo": "b965716505e0ee4b5e4fd72357540991344b8344947b545d6c33f5a4b86c5d4c",
}


def exact_commit(repo, revision):
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("expected a full Git commit ID")
    if git(repo, "rev-parse", "--verify", revision + "^{commit}").decode().strip() != revision:
        raise ValueError("expected a commit object")


def tree(repo, revision, paths=()):
    exact_commit(repo, revision)
    listing = git(repo, "ls-tree", "-rlz", revision, "--", *paths)
    entries = listing.rstrip(b"\0").split(b"\0") if listing else []
    if not 0 < len(entries) <= MAX_FILES:
        raise ValueError("Git tree exceeds file count budget or is empty")
    contents = {}
    total = 0
    for entry in entries:
        metadata, raw_name = entry.split(b"\t", 1)
        mode, kind, oid, size = metadata.split()
        name = raw_name.decode("ascii")
        parts = name.split("/")
        if (any(not re.fullmatch(r"[A-Za-z0-9_.-]+", p) or p in {".", "..", ".git"}
                for p in parts) or mode != b"100644" or kind != b"blob"):
            raise ValueError("unexpected path, mode or object in Space tree")
        size = int(size)
        total += size
        if size > MAX_BLOB or total > MAX_TOTAL:
            raise ValueError("Git content exceeds byte budget")
        content = git(repo, "cat-file", "blob", oid.decode("ascii"))
        if content.startswith(b"version https://git-lfs.github.com/spec/v1"):
            raise ValueError("Space payload contains a Git LFS pointer")
        contents[name] = content
    return contents


def _mit_card(card):
    lines = card.splitlines()
    if not lines or lines[0] != b"---":
        return False
    try:
        end = lines.index(b"---", 1)
    except ValueError:
        return False
    # Reject duplicate or noncanonical license fields, including whitespace aliases.
    fields = [line for line in lines[1:end] if re.match(rb"^\s*license\s*:", line)]
    return fields == [b"license: mit"]


def bundle(source, revision, *, require_mit=False):
    data = tree(source, revision, PACKAGE_PATHS)
    if "deploy/hf/README.md" not in data:
        raise ValueError("missing Space card")
    mit = _mit_card(data["deploy/hf/README.md"])
    if require_mit and not mit:
        raise ValueError("reviewed MIT Space card required for new build")
    if mit:
        data = tree(source, revision, (*PACKAGE_PATHS, "LICENSE"))
        if "LICENSE" not in data or sha256(data["LICENSE"]).hexdigest() != WINK_MIT_LICENSE_SHA256:
            raise ValueError("missing or unreviewed WINK MIT source notice")
        for name, digest in A11OY_APACHE_NOTICE_SHA256.items():
            if name not in data or sha256(data[name]).hexdigest() != digest:
                raise ValueError("missing or unreviewed shared Apache license notice")
    # Historical card commits deliberately preserve the previous exact overlay.
    data["README.md"] = data.pop("deploy/hf/README.md")
    if not REQUIRED <= data.keys():
        raise ValueError("missing required Python Space files")
    data["SOURCE_REVISION"] = (revision + "\n").encode("ascii")
    return data


def materialize(data, out):
    if out.exists() or out.is_symlink():
        raise ValueError("bundle destination must be new")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp) / "payload"
        for name, raw in data.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        stage.rename(out)


def change_set(before, after):
    return [{"path": name, "action": "restore" if name in before else "remove",
             "post_sha256": sha256(after[name]).hexdigest(),
             "restore_sha256": sha256(before[name]).hexdigest() if name in before else None}
            for name in sorted(after) if before.get(name) != after[name]]


def rollback_plan(source, revision, hub, observed_post=None):
    manifest = json.loads(BASELINE.read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "prior.zip"
        nginx["capture"](hub, source, archive, manifest)
        with ZipFile(archive) as z:
            before = {name: z.read(name) for name in manifest["files"]}
    overlay = bundle(source, revision)
    after = {**before, **overlay}
    if observed_post is not None:
        exact_commit(hub, observed_post)
        parents = git(hub, "show", "-s", "--format=%P", observed_post).decode().strip()
        if parents != manifest["hub_commit"]:
            raise ValueError("post-publication parent differs from the nginx baseline")
        if tree(hub, observed_post) != after:
            raise ValueError("post-publication tree differs from the exact Python overlay")
    return {"schema": "wink.nginx-rollback-review/v1", "state": (
                "LOCAL_POST_COMMIT_MATCHES" if observed_post else "PROJECTED_OVERLAY"),
            "archive_revision": manifest["hub_commit"], "archive_tree": manifest["git_tree"],
            "github_source": revision, "post_commit": observed_post, "changes": change_set(before, after),
            "unchanged": sorted(k for k in before if before[k] == after[k]),
            "provider_write": False, "live_head_verified": False, "runtime_image_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="operation", required=True)
    build = subs.add_parser("build")
    build.add_argument("--out", type=Path, required=True)
    plan = subs.add_parser("rollback-plan")
    plan.add_argument("--hub-git", type=Path, required=True)
    plan.add_argument("--observed-post")
    for sub in (plan, build):
        sub.add_argument("--source-git", type=Path, default=Path("."))
        sub.add_argument("--source-sha", required=True)
    args = parser.parse_args()
    try:
        if args.operation == "build":
            data = bundle(args.source_git, args.source_sha, require_mit=True)
            materialize(data, args.out)
            report = {"files": len(data), "github_source": args.source_sha}
        else:
            report = rollback_plan(args.source_git, args.source_sha, args.hub_git, args.observed_post)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{args.operation} failed: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
