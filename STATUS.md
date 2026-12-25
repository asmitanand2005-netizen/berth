# Status

Read this first after a restart, then run `make studio-up`.

- **M1, M2, M3:** done and on `main`. Evidence is in `docs/verification/`.
- **M4:** on branch `m4-gitops`, checked out in the worktree `~/berth-cache/m4`. Written but
  not yet run on a cluster. Next: merge `main` into it, `make studio-down`, `make studio-up`
  from the worktree, `tests/idempotent.sh`, `make test-live`, the Git-commit check,
  `make test-faults`, then an independent check.
- **To repeat before the end:** `make bench-fallback`, because M3 and M4 add
  background work on the CPU.
