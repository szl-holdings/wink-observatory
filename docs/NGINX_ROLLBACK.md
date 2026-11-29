# Rehearse the November 29 WINK nginx source rollback

The current rollback baseline is `daa2bce51d03e28a690ba73282e19fcb6ef82fd3`.
Hub card PR 1 corrected the protocol and A10 explanations. The README was the only changed
file. The 15 files in the new tree total 60,853 bytes. Capture and restore select
the manifest at `docs/rollback/wink-nginx-daa2bce5.json`. The prior manifest remains
under its original revision. Both retain the same index and Dockerfile fingerprints.
The running image digest remains unknown.

### Historical November 29 baseline

The public Space used commit `69035937baea0c74d48797d88ed2d0e0ccca8296`.
Its git tree `1953e158e0a2476d7fe3c44616c7234c5b62778d` holds 15 ordinary
files totalling 60,647 bytes. Its `index.html` matches the GitHub
`frontend/index.html` at historical main commit
`cf23320e18c04b1441937e7802f1acff88dfd88a`. The reviewed baseline
binds each path, mode, size and SHA-256. The Dockerfile uses the floating
base image tag `nginx:alpine`. The public runtime metadata did not expose
the digest of the actual image deployed at observation time.

From the canonical GitHub checkout with historical main objects available,
fetch the public Hub objects into a new local clone. Both commands below
operate solely on local objects and filesystem paths after the clone.

```sh
git clone --bare https://huggingface.co/spaces/SZLHOLDINGS/wink-observatory wink-hub.git
python scripts/wink_nginx_rollback.py capture --hub-git wink-hub.git --source-git . --archive wink-nginx.zip
python scripts/wink_nginx_rollback.py restore --archive wink-nginx.zip --out wink-restore
```

Capture checks the immutable Hub commit and full tree and matches the index to
the GitHub source bytes. Restore verifies membership, nested paths, byte counts
and SHA-256 before creating `wink-restore/source/`. Existing backups and
restore destinations are preserved. The output records the source pins and ZIP
digest. A successful rehearsal covers these 15 source files only.

The default production publisher path enforces its separate four-file static
rollback contract. Before enabling a provider restore of an nginx-backed Space, the
owner must separately review the current provider head, the exact files that a
complete restore would replace or remove, the image identity (or limits on
reproducing it), the maintenance window and the existing protected environment
requirements. These local commands do not dispatch a workflow.

## Review the file changes for a Python migration

Both the manual publisher and Docker CI construct the payload from the pinned
Git blobs. After fetching the public Hub objects as above, project the prior
nginx tree with that exact Python payload overlaid:

```sh
python -I -B scripts/wink_python_bundle.py rollback-plan --hub-git wink-hub.git --source-sha "$(git rev-parse HEAD)"
```

The JSON lists the files to restore, files introduced by Python that would
need removal, and unchanged files. Each proposed change carries its
post-publication SHA-256 and, where applicable, its prior SHA-256. After a
publication, fetch the Hub objects again and supply `--observed-post` with
the full provider commit SHA. The tool requires a single direct child of the
archived revision and compares every path, mode and byte against the projected
overlay. A different parent, unexpected file or content difference stops the
plan. A local Git object does not establish which revision is currently live.
The running image digest, provider restore and protected release decision
still require separate evidence.

## Protected release and restoration of the reviewed baseline

The Python publisher offers an explicit nginx source rollback option for the
exact provider baseline above. Before selecting it, review the current provider
head, the output of the rollback projection, the floating prior image tag, the
maintenance window and organization runtime/billing eligibility. The workflow
rehearses a restore of all 15 source files and saves the complete recovery
archive and change list before its normal compare-and-swap publication step.

If the Python deployment needs to be reversed, use **Restore reviewed WINK
nginx source** on protected main. Supply the exact GitHub revision used to
publish Python and the current Hub commit. It must be the immediate child of
the archived nginx revision and match the exact Python overlay. The workflow
requires explicit review of the window and restore scope in the same protected
production environment. It restores only changed prior files and removes only
paths introduced by that overlay. The rollback verifies complete Git tree
identity and the public homepage bytes. A different provider parent or any
unexpected file change stops the restore. Source restoration cannot prove the
prior floating image digest or renew a fleet observation.
