"""Restore only the exact Python overlay of the retained WINK nginx source."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from runpy import run_path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
bundle = run_path(str(HERE / "wink_python_bundle.py"))
nginx = run_path(str(HERE / "wink_nginx_rollback.py"))
SPACE = "SZLHOLDINGS/wink-observatory"


def restore_operations(plan, source, add, remove):
    ops = []
    for change in plan["changes"]:
        path = change["path"]
        if change["action"] == "restore":
            ops.append(add(path_in_repo=path, path_or_fileobj=source[path]))
        elif change["action"] == "remove" and path not in source:
            ops.append(remove(path_in_repo=path))
        else:
            raise ValueError("Unrecognized or contradictory prior source change")
    return ops


def execute(source, revision, hub, observed, archive, api, add, remove):
    manifest = json.loads(nginx["BASELINE"].read_bytes())
    # This verification includes the exact single parent, the entire deployed overlay
    # (every path/byte/mode) and the original historical GitHub homepage.
    plan = bundle["rollback_plan"](source, revision, hub, observed)
    nginx["capture"](hub, source, archive, manifest)
    with ZipFile(archive) as snapshot:
        prior = {name: snapshot.read(name) for name in manifest["files"]}
    info = api.space_info(SPACE)
    if info.id != SPACE or info.private is not False or info.sdk != "docker" or info.sha != observed:
        raise ValueError("Current public Docker Space is not the reviewed exact Python child")
    ops = restore_operations(plan, prior, add, remove)
    result = api.create_commit(repo_id=SPACE, repo_type="space", parent_commit=observed,
                               operations=ops, commit_message="Restore reviewed WINK nginx source " + manifest["hub_commit"])
    if not isinstance(result.oid, str) or not re.fullmatch(r"[0-9a-f]{40}", result.oid) or api.space_info(SPACE).sha != result.oid:
        raise ValueError("Restored Hub revision readback failed")
    return result.oid


def main():
    from huggingface_hub import CommitOperationAdd, CommitOperationDelete, HfApi
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--hub-git", type=Path, required=True)
    parser.add_argument("--expected-post", required=True)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get("WINK_RESTORE_REVIEWED") != "true" or not os.environ.get("HF_TOKEN"):
        raise ValueError("Owner-reviewed restore scope or publisher binding unavailable")
    commit = execute(args.source, args.source_sha, args.hub_git, args.expected_post,
                     args.archive, HfApi(token=os.environ["HF_TOKEN"]), CommitOperationAdd, CommitOperationDelete)
    print(commit)


if __name__ == "__main__":
    main()
