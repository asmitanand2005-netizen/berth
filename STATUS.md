# Status

Read this first after a restart, then run `make studio-up` on `main`.

- **M1 to M4:** done and on `main`. Evidence is in `docs/verification/`.
- **Now:** repeating `make bench-fallback` on `main` with Argo CD, KEDA and the mock in
  place (200 requests at 256 tokens, 50 at 512, 2 concurrent).
- **Next:** write HANDOFF.md, then stop. M5 needs the owner's OK and a T4.
