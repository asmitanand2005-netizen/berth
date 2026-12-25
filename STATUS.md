# Status

Read this first after a restart, then run `make studio-up`.

- **M1, M2:** done and on `main`. An independent check of M2 found router bugs (bad
  requests counted as demand, a way round the slot limit) and weak tests. They are
  fixed on this branch.
- **M3:** on branch `m3-scale-to-zero`. The mock GPU, ScaledObject and drain are built.
  Next: `make studio-up` with the fixed router, `make test-live`, then
  `make test-scale` (10 cycles, about 45 min) and `make test-scale-full` (about 25 min).
- **M4:** design reviewed, not started. See DECISIONS.md.
- **To repeat before the end:** `make bench-fallback`, because M3 and M4 add
  background work on the CPU.
