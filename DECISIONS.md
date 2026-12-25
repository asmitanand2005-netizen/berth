# Decisions

Design decisions made while working alone, newest last. Small reversible choices
are one line each at the end.

## D1. Timing of the wake signal (M3, 2026-12-25)

- **Context:** one CPU reply that takes under a second must still wake the GPU pod.
- **Options:** (A) scrape 15 s, poll 15 s, window 2 min. (B) 5 s, 5 s, 1 min.
  (C) 5 s, 5 s, 30 s.
- **Choice:** B, with a scrape job for the router alone.
- **Reason:** the window holds about 12 scrapes, so a few missed ones do not matter.
- **Trade-off:** the pod stays up to a minute longer than the 300 s cooldown.
- **Reviewer:** agreed. Against it: 2 minutes would ride out longer stalls. Also warned
  that a scrape annotation plus the new job would double every sum, so it was removed.
- **Known gap:** a request that arrives before the first scrape of a new router is
  not seen as an increase.
- **Undo:** edit `deploy/base/scaledobject.yaml` and `deploy/platform/prometheus.yaml`.

## D2. Missing metrics are not zero demand (M3, corrected after a test)

- **Options:** (A) `ignoreNullValues: true`. (B) `false`. (C) B plus KEDA's `fallback`.
- **Choice:** B. With A, an empty result counts as zero demand on every poll. With B it is
  an error, and KEDA normally leaves the pod alone.
- **What the test showed:** B is not a guarantee. With Prometheus down during a stream,
  KEDA scaled to zero 62 s after the first failed query, at a 60 s cooldown
  (`docs/verification/M3-prometheus-outage.txt`). The stream still delivered all 2,700
  tokens, because the pod drains (D5).
- **Likely cause, from reading KEDA 2.21.2:** a failed query closes the trigger cache. If
  the scaling loop is using it at that moment, `getScalerState` drops the "cache closed"
  error and returns "inactive, no error". Not confirmed with the KEDA project.
- **So:** if Prometheus is down for longer than the cooldown, expect the pod to go. Running
  answers finish and new requests go to CPU.
- **Why not C:** a fallback of one replica would also start the GPU from zero whenever
  Prometheus is down.
- **Reviewer (before the test):** agreed with B, and expected the pod to stay.
- **Undo:** one field per trigger.

## D3. How the router learns that the GPU is ready (M3)

- **Options:** (A) poll `/health` through the Service. (B) watch EndpointSlices.
  (C) always try the GPU first.
- **Choice:** A, with a new connection for every GPU health check and request, and three
  slow replies in a row before the GPU counts as down.
- **Reason:** no cluster permissions needed, and a refused connection falls back to CPU.
- **Trade-off:** the router can be up to a second behind.
- **Reviewer:** agreed, and pointed out that a kept-alive connection would keep reaching
  a pod that has left the Service.
- **Undo:** `Router.watch_gpu` in `router/berth_router/app.py`.

## D4. How tests get a short cooldown (M3)

- **Options:** (A) the test patches the live ScaledObject and restores it. (B) a third
  overlay. (C) test only at 300 s.
- **Choice:** A, plus one full cycle at the 300 s in Git.
- **Reviewer:** preferred B, because it is reviewable and survives a crashed test.
- **Why not B:** no test can settle it, so the rule is to stay close to PLAN.md, which
  lists two overlays, and to pick what is easiest to undo. `studio-up` puts back
  a cooldown left behind by a crash.
- **Changed because of the review:** the short cooldown is 60 s, not 30 s. At 30 s, window
  plus cooldown (90 s) is less than the mock's start-up, so KEDA could remove a pod
  before it was ever ready.

## D5. Draining the GPU pod (M3)

- **Options:** (A) in-flight trigger, preStop delay and a long grace period. (B) the
  trigger alone. (C) warn the router before scale-down.
- **Choice:** A, corrected by the review: preStop first makes readiness fail, waits 10 s,
  and only then does the server get SIGTERM.
- **Reason:** when a Service has no ready pod left, Kubernetes keeps sending traffic to a
  terminating pod for as long as its readiness probe passes. A plain delay
  would not have drained anything.
- **Trade-off:** every scale-down takes 10 s longer, and the grace period (600 s) must
  outlast the longest answer.
- **Reviewer:** agreed with A in this form. C is cleaner, but KEDA has no such hook.
- **Undo:** `deploy/overlays/local/mock-gpu.yaml`.

## Small choices

- 2026-12-25: M2's final benchmark was not run again. `autopilot.md` says it was
  cut off, but both files from commit c72546b are complete (200 and 50 requests).
