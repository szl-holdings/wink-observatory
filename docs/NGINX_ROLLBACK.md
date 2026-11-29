# Rehearse the November 29 WINK nginx source rollback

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

The production publisher still enforces its separate four-file static rollback
contract. Before enabling a provider restore of an nginx-backed Space, the
owner must separately review the current provider head, the exact files that a
complete restore would replace or remove, the image identity (or limits on
reproducing it), the maintenance window and the existing protected environment
requirements. This rehearsal does not change or dispatch that workflow.
