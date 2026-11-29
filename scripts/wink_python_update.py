"""Rehearse a WINK Python update or restore its exact immediate Hub predecessor."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from runpy import run_path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
pack = run_path(str(HERE / "wink_python_bundle.py"))
git = pack["git"]
restore_operations = run_path(str(HERE / "restore_wink_nginx.py"))["restore_operations"]
SPACE = "SZLHOLDINGS/wink-observatory"
CORE = ("app.py", "Dockerfile", "requirements.txt", "backend/api.py")


def sha(value):
    if not re.fullmatch(r"[a-f0-9]{40}", value):
        raise ValueError("Full Git SHA required")
    return value


def recorded_source(files):
    value = files.get("SOURCE_REVISION", b"").decode("ascii")
    if not re.fullmatch(r"[a-f0-9]{40}\n", value):
        raise ValueError("Missing exact Python source pin")
    return value.strip()


def prove_prior(source, head, files):
    prior = recorded_source(files)
    git(source, "merge-base", "--is-ancestor", prior, sha(head))
    for path in CORE:
        if files.get(path) != git(source, "show", prior + ":" + path):
            raise ValueError("Prior Python core differs from protected source: " + path)
    return prior


def direct_child(hub, parent, child):
    if git(hub, "show", "-s", "--format=%P", sha(child)).decode().strip() != sha(parent):
        raise ValueError("Expected exact and only Hub parent")


def review(source, head, hub, baseline, child=None):
    prior = pack["tree"](hub, sha(baseline))
    source_before = prove_prior(source, head, prior)
    source_after = head
    if child:
        direct_child(hub, baseline, child)
        deployed = pack["tree"](hub, child)
        source_after = prove_prior(source, head, deployed)
    if source_before == source_after:
        raise ValueError("Expected distinct Python source revisions")
    after = {**prior, **pack["bundle"](source, source_after)}
    if child and after != deployed:
        raise ValueError("Full Hub child is not the exact authorized overlay")
    changes = pack["change_set"](prior, after)
    restored = dict(after)
    for operation in changes:
        name = operation["path"]
        if operation["action"] == "restore":
            restored[name] = prior[name]
        else:
            del restored[name]
    if restored != prior:
        raise ValueError("Exact prior tree did not round-trip")
    return prior, {"schema": "wink.python-update-rollback/v1", "prior_hub": baseline,
                   "prior_tree": git(hub, "rev-parse", baseline + "^{tree}").decode().strip(),
                   "prior_source": source_before, "upgrade_source": source_after,
                   "observed_upgrade": child, "changes": changes,
                   "files": {path: sha256(data).hexdigest() for path, data in sorted(prior.items())},
                   "source_restoration_rehearsed": True, "runtime_image_verified": False}


def archive_prior(directory, prior, plan):
    directory.mkdir(parents=True, exist_ok=False)
    archive = directory / "prior.zip"
    with ZipFile(archive, "x", compression=ZIP_DEFLATED) as output:
        for name, data in sorted(prior.items()):
            output.writestr(name, data)
    with ZipFile(archive) as source:
        if source.namelist() != sorted(prior) or any(source.read(name) != prior[name] for name in prior):
            raise ValueError("Archived prior source differs from captured tree")
    plan["archive_sha256"] = sha256(archive.read_bytes()).hexdigest()
    (directory / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")


def execute_restore(source, head, hub, baseline, child, api, add, remove):
    prior, plan = review(source, head, hub, baseline, child)
    info = api.space_info(SPACE)
    if info.id != SPACE or info.private is not False or info.sdk != "docker" or info.sha != child:
        raise ValueError("Space identity, SDK, visibility or current revision differs")
    ops = restore_operations(plan, prior, add, remove)
    if git(source, "ls-remote", "origin", "refs/heads/main").decode().strip() != head + "\trefs/heads/main":
        raise ValueError("Protected main moved before restoration")
    result = api.create_commit(repo_id=SPACE, repo_type="space", revision="main", parent_commit=child,
                               operations=ops, commit_message="Restore reviewed WINK Python source " + baseline)
    revision = sha(result.oid)
    if api.space_info(SPACE).sha != revision:
        raise ValueError("Restored revision readback failed")
    return revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "restore", "verify-update", "verify-restore"])
    parser.add_argument("--hub", type=Path, required=True)
    parser.add_argument("--main", required=True, type=sha)
    parser.add_argument("--baseline", required=True, type=sha)
    parser.add_argument("--child", type=sha)
    parser.add_argument("--restored", type=sha)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    source = Path(".")
    if args.action in ("restore", "verify-update", "verify-restore") and not args.child:
        parser.error("The exact upgrade child is required")
    if args.action == "restore":
        if os.environ.get("WINK_RESTORE_REVIEWED") != "true" or not os.environ.get("HF_TOKEN"):
            parser.error("Owner-reviewed restoration and provider binding required")
        from huggingface_hub import CommitOperationAdd, CommitOperationDelete, HfApi
        print(execute_restore(source, args.main, args.hub, args.baseline, args.child,
                              HfApi(), CommitOperationAdd, CommitOperationDelete))
        return
    prior, plan = review(source, args.main, args.hub, args.baseline, args.child)
    if args.action == "prepare":
        if not args.out:
            parser.error("Archive directory required")
        archive_prior(args.out, prior, plan)
    elif args.action == "verify-update" and plan["upgrade_source"] != args.main:
        raise ValueError("Provider child source differs from the requested protected release")
    elif args.action == "verify-restore":
        if not args.restored:
            parser.error("Expected restored Hub revision")
        direct_child(args.hub, args.child, args.restored)
        if pack["tree"](args.hub, args.restored) != prior:
            raise ValueError("Restored Hub tree differs from complete prior source")
    print(json.dumps(plan, sort_keys=True))


if __name__ == "__main__":
    main()
