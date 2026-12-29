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

## D6. What Argo CD manages (M4, 2026-12-25)

- **Options:** (A) only the Berth overlay; `studio-up` keeps installing the charts with
  Helm. (B) Prometheus, Grafana and KEDA too, so Helm installs only Argo CD itself.
- **Choice:** B, as an "app of apps": `studio-up` applies one root Application, which
  renders `deploy/argocd/apps`.
- **Reviewer:** picked A. Grafana's chart generates a random password on every render, so
  Argo CD would see a permanent difference. A needs a reworded PLAN.md, which says
  "every cluster change".
- **Test that settled it:** each chart was rendered twice. Grafana's renders differed, but were the
  same with `admin.existingSecret`. Prometheus and KEDA were already stable. (Output not saved.)
- **Trade-off:** Argo CD downloads the three charts itself, so our checksums cover only
  the copies used to fill the image cache. Chart versions are written in two files, and
  `make test` compares them.
- **Undo:** go back to `ensure_release` for each chart.

## D7. Which commit runs (M4)

- **Options:** (A) always `main`. (B) the branch that is checked out. (C) refuse unpushed
  work.
- **Choice:** B plus C: `studio-up` stops if `deploy/` differs from the branch on
  GitHub, and waits until every Application is healthy at exactly that commit.
- **Reviewer:** the same. Against it: what runs depends on who ran the script, and
  deleting a merged branch breaks the Applications until `studio-up` runs on `main`.
- **Undo:** the `revision` parameter in `deploy/argocd/root.yaml.tmpl`.

## D8. How a commit reaches the cluster (M4)

- **Options:** (A) Argo CD's default polling, 2 to 3 minutes. (B) faster polling. (C) a
  forced refresh.
- **Choice:** A. `studio-up` asks for a refresh to save time, but the "Git commit alone"
  check uses plain polling.
- **Reviewer:** the same.

## D9. Injecting faults while Argo CD repairs drift (M4)

- **Options:** (A) pause syncing for the test. (B) commit the fault and revert it.
  (C) no self-heal at all.
- **Choice:** A. The pause covers the root too, because the root would undo it.
- **Reviewer:** A, by switching off `selfHeal`. The Argo CD docs say that is not enough
  for an Application with several sources, so the test sets `automated.enabled: false`.
  That field is written out in Git, or Argo CD would not restore it.
- **Trade-off:** a killed test leaves syncing paused until the next `studio-up`, which
  also removes a leftover KEDA pause (added after the independent check).

## D10. Protecting the replica count (M4)

- **Options:** (A) leave `replicas` out of Git. (B) also `ignoreDifferences` with
  `RespectIgnoreDifferences`. (C) `ignoreDifferences` alone.
- **Choice:** C, plus a test that Git never sets it.
- **Reviewer:** proposed C. From Argo CD's source, `RespectIgnoreDifferences` writes the
  last seen replica count back on each sync, which could undo a scale-up.

## D11. Counting lost streams (M4)

- **Options:** (A) the test client counts. (B) also a router metric and a panel.
- **Choice:** A. The client sees what a user loses, and PLAN.md lists neither.
- **Reviewer:** the same. Against it: losses outside a test stay invisible.

## D12. The vLLM image (M5)

- **Context:** the T4 machine's driver is unknown. v0.32.0 is the last release with CUDA
  12.9 images. Later ones need a driver with CUDA 13.
- **Options:** (A) v0.32.0 for CUDA 12.9. (B) v0.36.0. (C) v0.36.0 in compatibility mode.
- **Choice:** A, by digest. It runs on the widest range of drivers.
- **A bug found on CPU:** the official image cannot start on any machine. It contains a
  CUDA 13 build of `torchcodec`, and vLLM crashes on importing it
  ([issue 63121](https://github.com/vllm-project/vllm/issues/63121), open). That package only
  decodes audio and video. The Deployment hides it with an empty folder, and vLLM carries on
  without it. An own image with a repaired package would also work, but adds an 11 GB image
  to build and keep.
- **Trade-off:** an older release. vLLM is also slower on a T4 than it could be: its fast
  attention kernels are switched off for this GPU
  ([issue 60821](https://github.com/vllm-project/vllm/issues/60821)), in new releases too.
- **Reviewer:** the same choice. Against it: on a recent driver B would work and be newer.
  The reviewer did not know about the bug.
- **Evidence:** `docs/verification/M5-prep.txt`. On a T4 since 2026-12-25:
  `docs/verification/M5-vllm-first-start.txt`.
- **Undo:** the image line, the pins in `versions.env` and the `no-torchcodec` volume.

## D13. A GPU that stops answering (M5)

- **Context:** two requests to a frozen server waited until the client gave up.
- **Options for the request:** (A) 503 with `Retry-After`. (B) move it to CPU, because the
  client has seen nothing yet.
- **Choice:** A. PLAN.md says that a running answer never moves, and B could push 64 waiting
  requests onto two CPU slots. To make a 503 possible, the router now sends its headers with
  the first token: vLLM says 200 before it has done any work.
- **Options for the limit:** (A) 30 s per request. (B) 30 s without output for *anybody*, plus
  300 s for any single token.
- **Choice:** B. On a T4, 64 long prompts can queue for minutes behind each other, and A
  would call that frozen. After a stall only a real token makes the GPU trusted again,
  because vLLM's `/health` stays 200 when its engine hangs.
- **Requests without streaming** are now streamed from the GPU and put together in the
  router. Otherwise slow and frozen look the same.
- **Trade-off:** a client that does not retry sees an error that the CPU could have avoided.
  One stuck request among healthy ones waits 300 s. Both limits are still guesses: a freeze has
  only run with the mock.
- **Reviewer:** the same choices, and it proposed the limit across all requests. It would
  clear a stall at a pod restart; I ask for a token, which also covers a server that recovers.
- **Undo:** `GPU_IDLE_SECONDS` and `GPU_TOKEN_SECONDS` in `deploy/base/router.yaml`.

## D14. Probes that ask for a token (M5)

- **Options:** (A) `/health` for everything. (B) a small script that needs a real answer.
- **Choice:** B, `deploy/base/gpu_probe.py`, for the mock and for vLLM, so CPU tests it.
  - *Ready:* one real token since the container started, and not draining.
  - *Live:* the token counter moved since the last check, or one token within 20 s. A busy
    server gets no extra work.
  - *Drain:* leave the Service, then wait up to 500 s until `/load` is 0. vLLM's own drain
    (30 s) is only a second net.
- **Also fixed:** the drain mark was a file that survived a container restart, so a restarted
  server would never have become ready.
- **Trade-off:** own code decides about restarts, so a mistake can kill a healthy pod.
- **Reviewer:** the same design. It would skip the check on an idle server. I kept it: after
  the router gives up on a frozen server, that server looks idle.
- **Undo:** put `httpGet: /health` back.

## D15. CPU and memory for vLLM (M5)

- **Choice:** request 1 CPU and 4 GiB, limit 7 GiB, no CPU limit. With the other pods that is
  3.75 of 4 CPUs, if the T4 machine has 4.
- **Why no CPU limit:** loading may use what is free. llama.cpp keeps its two CPUs, because
  requests decide who wins.
- **Trade-off:** guesses. Step 1 of the runbook checks the machine first.
- **Reviewer:** the same numbers. Against it: k3s and Docker run outside these requests, so
  the fallback may still be slower while vLLM loads.

## D16. Long tests in pieces (M5)

- **Context:** the Studio sleeps after 10 idle minutes, and that destroys the cluster.
- **Choice:** a fixed plan written down first, one piece of at most 8 minutes per call, saved
  and pushed (`bench/pieces.py`). Every request is written down before it is sent.
- **What keeps it honest:** a failed piece is never repeated. An interrupted one is, and its
  lost requests are reported. Pieces of different code or machines are refused. p95 comes from
  all requests together, not from the pieces' p95s.
- **Ten minutes at zero:** the Deployment's `generation` goes up with every scaling. If it is
  the same after 10 minutes, nothing scaled in between, also while nobody was looking.
- **Changed tests:** every cycle now starts with no pod, and requests during a drain are a
  separate piece. The long stream uses a 60 s cooldown, because a T4 cannot write for 360 s
  within its context limit.
- **Trade-off:** each piece warms up again, which can hide a slow decline.
- **Reviewer:** the same design.

## D17. Prometheus outage: a proposal, not built

- **Problem:** if Prometheus is down for longer than the cooldown, KEDA can remove a busy pod
  (D2).
- **Options:** (A) KEDA's `fallback`. (B) a longer cooldown. (C) let KEDA read the requests in
  flight from the router itself, with its `metrics-api` scaler and `format: prometheus`.
  (D) the push scaler that PLAN.md lists as optional after M6.
- **Proposal:** C, for the in-flight trigger only. "Busy" then no longer depends on Prometheus,
  and it is a change of one trigger. KEDA 2.21.2 accepts a label selector there:
  `berth_inflight_requests{backend="gpu"}` (read in its source, not tried).
- **Why not the others:** A would start the GPU whenever Prometheus is down, and D2's error
  may never reach it. B only makes the gap rarer. D is the clean end state, but a new service.
- **What stays:** a new request cannot wake the GPU during an outage, and gets a CPU answer.
- **Against it:** KEDA then depends on the router, and a router restart reads as "not busy".
- **Reviewer:** the same proposal.

## D18. The CPU fallback keeps two at once, and the 2 s limit goes (M5)

- **Decided by the owner on 2026-12-25, before any T4 result.**
- **Context:** PLAN.md asked for a p95 under 2 s at 2 concurrent. Three full runs on the CPU
  machine gave 1.93 s (`2026-12-25T0543-c72546b`), 1.93 s (`2026-12-25T0955-9701768`) and
  2.12 s (`2026-12-25T120923-fallback-256`, 178 of 200 requests, then it stopped itself).
  Ordinary activity on the machine was enough to decide between pass and fail.
- **Options:** (A) one request at a time. (B) 3 CPUs for llama.cpp. (C) keep 2 and publish what
  is measured.
- **Choice:** C. Keep Qwen3-0.6B, 2 CPUs and 2 concurrent. No claim says "under 2 s" any more.
- **Reason:** refusing a second user is worse than a slightly slower first token.
- **The rule for the T4 machine:** measure 2 concurrent, then 1, and record both. If p95 at 2 is
  **2.5 s or less**, keep 2 and publish that number. If it is higher, switch to 1. The rule does
  not change after the data is seen.
- **How it is held:** the benchmark no longer stops early, so it always measures the real p95.
  It writes down what the rule says. `make test` fails if the router disagrees with the first
  complete run on a machine with a GPU, so a second try for a better number does not count.
- **Rehearsed on the CPU machine:** p95 1.83 s at 2 and 1.00 s at 1, 200 of 200 each
  (`2026-12-25T163310-fallback-256`). With the limit set to 1 for a trial, the live checks and a
  scaling cycle passed (`docs/verification/M5-fallback-rule.txt`).
- **Trade-off:** a slower first token than PLAN.md first promised. When two prompts arrive
  together, both wait for both.
- **My view before the decision:** I had recommended A.
- **Undo:** `CPU_MAX_CONCURRENT` in `deploy/base/router.yaml`.
- **Applied on the T4 machine, 2026-12-25:** p95 at 2 at once was **5.85 s** (p50 3.88 s, max
  7.37 s, 200 of 200 answered, `2026-12-25T174558-fallback-256`). That is over 2.5 s, so the
  router limit is now 1. The owner also asked for one llama.cpp slot, so `--parallel` is 1 and
  `--ctx-size` 768, the same 768 tokens per slot as before.
- **What is missing:** the owner stopped that run before its 200 requests at 1 at once, to save
  T4 time. So there is no full number to publish at 1 yet. One later piece of 50 requests, with
  the new setting, had p95 2.80 s (`2026-12-25T185625-fallback-256`, partial).
  **Closed on 2026-12-28:** 200 of 200 at 1, p95 2.59 s (`2026-12-28T095058-fallback-256`).

## D19. Slow starts and KEDA: a known weakness and a proposal, not built (M5)

- **Decided by the owner on 2026-12-26:** the runbook goes on if the worst cold start is under
  300 s. The cooldown stays at 300 s. The old line was 240 s, and the worst start was 227.88 s.
- **What the line is not:** a limit in the cluster. KEDA removes a pod after one request when
  the demand window and the cooldown are over, about 360 s, ready or not. 300 s leaves less than
  one minute: in one measurement the pod went 351.82 s after the last request
  (`2026-12-26T133913-scale-idle`).
  Checked with a mock that starts in 300 s: one request, ready and answering after 311.28 s, not
  removed (`2026-12-26T135536-cold`).
- **Weakness:** if a start needs more than about 360 s and nobody asks again, the pod is
  removed before it was ever ready. The next request starts the same thing again.
- **Options for a fix:** (A) a longer cooldown. It costs idle GPU time after every use. (B) a
  third trigger that is active while a pod is wanted but not ready, from kube-state-metrics:
  `kube_deployment_spec_replicas - kube_deployment_status_replicas_ready` for `vllm`.
- **Proposal:** B. It holds the pod only while it starts. It needs its own limit, because a
  server that never becomes ready would otherwise hold the GPU for ever. Not built, not tried.

## D20. The first CPU answer has no 1 s limit in the tests (M5)

- **Decided by the owner on 2026-12-26, before step 7 ran on a T4.**
- **Context:** each scaling cycle checked that the CPU request which wakes the GPU took under
  1 s. On the T4 machine three such requests took 1.00, 0.32 and 0.27 s
  (`2026-12-25T183653-cold`), so the check could fail for a reason that has nothing to do with
  scaling.
- **Choice:** the limit is one Prometheus scrape interval, 5 s, and the time is recorded
  (`wake_request_s`). That is the real point: a request that starts and ends between two
  scrapes is never seen in flight, and must still wake the GPU through the demand counter.
- **What is lost:** the test no longer says anything about how fast the CPU is. The fallback
  benchmark does.

## D21. Stopping a GPU pod that has never answered (M5)

- **Context:** on the T4, KEDA removed a pod while vLLM was starting. It held the GPU for about
  600 s (`docs/verification/M5-vllm-stuck-while-terminating.txt`).
- **Cause: not proven.** What the source of vLLM 0.32.0 and the log show:
  - vLLM installs its SIGTERM handler after its imports. Before that, Linux drops the signal,
    because vLLM was process 1. This is a real gap, but the pod on the T4 was past it.
    Shown with the real image on the CPU machine: a signal 4 s after the start was ignored. With
    the fix the container ended after 1.1 s (`docs/verification/M5-stop-real-image.txt`).
  - There, the engine process waited 5 minutes for a front end that did not reply. A likely
    reason is that the signal arrived while the engine process was being started, so that the
    clean-up did not know about it. That does not explain why the pod stayed after the engine
    gave up at 18:32:05.
- **So the fix does not depend on the cause.** `deploy/base/gpu_server.py` is process 1 and runs
  the server as its child. If the pod is stopped before the server has ever answered, process 1
  ends, and the kernel kills everything else in the container.
- **Why "has never answered" and not "is not ready":** a draining pod is not ready either, and
  may still be writing answers. The readiness probe leaves the mark before the pod can
  become ready, so a pod without it has never had a client.
- **Options:** (A) a shorter grace period. It would cut running answers. (B) let `preStop` kill
  the server. It cannot: process 1 ignores signals from inside its container. (C) this one.
- **After the first answer** nothing changes: wait for running answers, then SIGTERM. New: a
  server that is still there 60 s after SIGTERM is killed. vLLM itself allows 30 s.
- **New clusters:** the first pod came from the Deployment itself, because Kubernetes starts one
  when no count is given. `studio-up` now creates it at zero. `replicas: 0` in Git would let
  Argo CD fight KEDA (D10).
- **Trade-off:** one more small process of our own in the GPU pod.
- **Undo:** remove `command` in both overlays, and `ensure_gpu_at_zero`.

## D22. How M6 measures (M6)

- **From the owner:** 1, 2, 4 and 8 clients, 20 cold starts on the final design only, no forced targets.
- **Decided by the owner on 2026-12-28, before any T4 measurement of M6:** a p99 limit of 1.0 s for the
  headline, 1,000 requests at 8 clients, and 300 at 1, 2 and 4.
- **Chosen by me:** 5 starts before and after a change.
- **Through the router, not straight to vLLM:** that is what a client sees, and the traffic itself keeps
  the pod up. The cost of the router is inside the numbers.
- **Levels take turns in blocks**, so that a slow drift (the fallback had one) does not hit one level only.
- **Quality:** the brief `M6_BLIND_QUALITY.md` did not exist. Multiple choice with a fixed rule needs no
  judge, so nobody can favour a model. It does not test writing.
- **Trade-off:** at 1, 2 and 4 clients p99 is the 4th worst of 300 requests. Rough, and said so wherever it is
  published. At 8 it is the 11th worst of 1,000.

## D23. When the router cannot connect to the GPU (M6, change 1)

- **Context:** in Part B one connection timed out after 2 s. The router then called the GPU down, and 62
  of 1,000 requests failed against one CPU slot.
- **Choice:** three attempts of 0.5 s each, 0.1 s apart, so at most 1.7 s before the CPU takes over instead of
  2 s. Only a connection that was never opened is tried again, so a request still never moves.
- **Only the health check says that the GPU is down**, with the same three attempts. The first version let one
  request that failed three times switch the GPU off for everybody. With 1 in 8 connections dropped
  that still refused 224 of 400 requests.
- **Nothing is hidden:** the router looks the name up itself, so the log and
  `berth_gpu_connect_failures_total{source,step}` name the step, DNS or connect, and
  `berth_gpu_connect_retries_total` counts the new attempts. `bench-throughput` reports both.
- **Trade-off:** a GPU that is really gone is noticed up to about 3 s later, and each request in that time
  loses up to 1.7 s.
- **Not solved:** why the connection failed on the T4.
- **Evidence:** `docs/verification/M6-C-cpu.txt`.

## D24. Keeping what vLLM compiles (M6, change 2)

- **Context:** the compile stage takes 54.64 s of a start, and its result was lost with every pod. vLLM's own
  log puts `torch.compile` at 48.83 s in start 5, so about 6 s of the stage may stay.
- **Options:** (A) mount a folder of the Studio disk as vLLM's cache. (B) bake the cache into an image.
  (C) a private copy per pod, and one file on the disk.
- **Choice:** C, `deploy/base/compile_cache.py`. vLLM 0.32.0 writes the model itself safely, but its index
  `vllm_compile_cache.py` in place, and half an index raises an error at the next start (read in its source).
  D21 kills pods in the middle of a start, so A could end in a crash loop. B needs a new 11 GB image for
  every change of a flag.
- **How:** saved only after the first answer, with a checksum, replaced in one step. A damaged file is
  ignored. If the server ends by itself before its first answer, the file is thrown away and the next try compiles.
- **Found in the cluster, not by the unit tests:** the private folder outlives a restart of the container, so
  a broken cache kept stopping the server. Every start now begins with an empty one.
- **Triton's kernels are kept too** (`TRITON_CACHE_DIR`), as vLLM's docs ask for when a cache is copied. They
  may also explain part of the 30 s of warm-up that are not graph capture. That is a guess.
- **Trade-off:** own code in the start of the GPU pod. If it fails, the server starts without a cache. A server
  that hangs because of its cache, instead of ending, is not covered. Nor is one that the kernel kills with
  the whole container for memory: the file stays, and the next start loads it again.
- **The file only grows:** what an older vLLM version or flag compiled stays in it. Saving needs about twice its
  size in memory. If either hurts, delete `~/berth-cache/compile-cache/vllm/compile-cache`, and the next start
  compiles.
- **Independent review on 2026-12-29:** no blocker (`docs/verification/M6-C-review.md`).
- **Undo:** remove `CACHE_KEPT` from the overlay.

## D25. A fixed KV cache size (M6, change 3)

- **Choice:** `--kv-cache-memory-bytes=8237500109`, the value that vLLM suggested on this T4 (7.67 GiB, it uses
  7.95 GiB today). Its log calls the flag `--kv-cache-memory`, which works only as an abbreviation.
- **Trade-off:** if less GPU memory is free one day, the start fails instead of adapting.
- **Alternative, not built:** `VLLM_ENABLE_STARTUP_PLAN=1` saves the same number in the cache of change 2 and
  measures again when less memory is free. Safer, but it depends on change 2 and was not what the owner approved.
- That plan is off by default in vLLM, so change 2 does not bring change 3 with it.
- **`test-stop` failed with this change** (`2026-12-29T103619-scale-stop`, 5 of 6 pieces run). The stop at 95 s needs
  a pod that has never answered, and this one already had. It was gone after 17.5 s and its GPU memory was free. The
  failed run stays as it is.
- **The last stop is now at 70 s** (owner, 2026-12-29). In the 5 cold starts with this change the weights were loaded
  63.3 to 69.3 s after the container started, and the pod was ready after 90.2 to 96.0 s. The checks and limits are
  the same.
- **Still open:** the change is kept only if a complete `test-stop` passes, with the stop during a running answer,
  which has not run with this change. It is the first test of session 2.
- **Undo:** remove the line.

## Small choices

- 2026-12-25: M2's final benchmark was not run again. `autopilot.md` says it was
  cut off, but both files from commit c72546b are complete (200 and 50 requests).
