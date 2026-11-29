#!/usr/bin/env python3
"""Capture or rehearse restoring the reviewed public nginx source, entirely offline."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

BASELINE = Path(__file__).resolve().parents[1] / "docs/rollback/wink-nginx-69035937.json"

def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          check=True, timeout=20).stdout

def verify_file(name: str, raw: bytes, pin: dict) -> None:
    if pin["mode"] != "100644" or len(raw) != pin["bytes"] or sha256(raw).hexdigest() != pin["sha256"]:
        raise ValueError(f"archived file differs from the reviewed source: {name}")

def capture(repo: Path, source: Path, archive: Path, manifest: dict) -> None:
    commit = manifest["hub_commit"]
    tree = git(repo, "rev-parse", f"{commit}^{{tree}}").decode().strip()
    if tree != manifest["git_tree"]:
        raise ValueError("Hub tree differs from the reviewed baseline")
    files = {}
    for row in git(repo, "ls-tree", "-rz", commit).split(b"\0"):
        if not row:
            continue
        meta, path = row.split(b"\t", 1)
        name = path.decode("utf-8")
        mode, kind, oid = meta.decode().split()
        pin = manifest["files"].get(name)
        if not pin or kind != "blob" or mode != pin["mode"]:
            raise ValueError("unexpected git entry in rollback tree")
        raw = git(repo, "cat-file", "blob", oid)
        verify_file(name, raw, pin)
        files[name] = raw
    if files.keys() != manifest["files"].keys():
        raise ValueError("Hub tree omitted a reviewed file")
    index = git(source, "show", manifest["github_index_source_commit"] + ":frontend/index.html")
    if index != files["index.html"]:
        raise ValueError("GitHub frontend differs from the deployed index")
    # Exclusive creation keeps an existing backup intact.
    with ZipFile(archive, "x", compression=ZIP_DEFLATED) as out:
        for name in sorted(files):
            out.writestr(name, files[name])

def restore(archive: Path, destination: Path, manifest: dict) -> None:
    """Materialize a new local checkout only after every member passes verification."""
    if destination.exists() or destination.is_symlink():
        raise ValueError("restore destination must be new")
    with ZipFile(archive) as z:
        members = z.infolist()
        expected = manifest["files"]
        if len(members) != len(expected) or {x.filename for x in members} != expected.keys():
            raise ValueError("archive members differ from the reviewed baseline")
        files = {}
        for item in members:
            name = item.filename
            parts = PurePosixPath(name).parts
            if not parts or name.startswith("/") or "\\" in name or ":" in name or ".." in parts:
                raise ValueError("unsafe archive member")
            if item.file_size != expected[name]["bytes"]:
                raise ValueError("archive member size mismatch")
            data = z.read(item)
            verify_file(name, data, expected[name])
            files[name] = data
    # Stage into a private directory beneath the newly reserved destination. A
    # caller never receives a partial tree under the validated checkout path.
    destination.mkdir(exist_ok=False)
    try:
        with tempfile.TemporaryDirectory(dir=destination) as tmp:
            root = Path(tmp) / "source"
            for name, raw in files.items():
                path = root / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(raw)
                path.chmod(0o644)
            root.rename(destination / "source")
    except BaseException:
        destination.rmdir()
        raise

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    cap = commands.add_parser("capture")
    cap.add_argument("--hub-git", type=Path, required=True)
    cap.add_argument("--source-git", type=Path, required=True)
    cap.add_argument("--archive", type=Path, required=True)
    res = commands.add_parser("restore")
    res.add_argument("--archive", type=Path, required=True)
    res.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(BASELINE.read_bytes())
        if args.operation == "capture":
            capture(args.hub_git, args.source_git, args.archive, manifest)
        else:
            restore(args.archive, args.out, manifest)
    except (ValueError, OSError, BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{args.operation} failed: {exc}\n")
    print(json.dumps({"operation": args.operation, "files": len(manifest["files"]),
                      "bytes": sum(f["bytes"] for f in manifest["files"].values()),
                      "hub_commit": manifest["hub_commit"], "git_tree": manifest["git_tree"],
                      "archive_sha256": sha256(args.archive.read_bytes()).hexdigest(),
                      "provider_write": False, "runtime_image_verified": False}))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
