# Berth build plan

Scale-to-zero LLM serving on Kubernetes. A smaller model on the CPU answers
immediately while the GPU pod wakes from zero.

**Status: M1 to M5 are done (2026-12-28). M6: parts A and B are done, in part C all three changes are kept and both T4 sessions have run. Open: the quality run, which failed its check, and the review.** Work through the milestones in order. Do not start
one until the previous "Done when" list passes. About 60 hands-on hours, solo.

## Environment

- Lightning AI Studio. M1 to M4 run on the CPU machine. M5 and M6 need the T4.
- Verified by hand: k3d, a custom `k3s-gpu` image and the NVIDIA device plugin.
  A pod ran `nvidia-smi` on the T4. Serving, autoscaling and recovery after a
  machine switch are not verified.
- Credit: 25 credits at about 0.55 an hour, so about 45 T4-hours.
- The Studio bills for the whole T4 session, including time at zero GPU pods.
- Assume a machine switch destroys the cluster. Keep manifests, model weights,
  image archives and results on the persistent Studio disk, outside the cluster.

T4-hour ceilings (limits, not targets):

| Use | Hours |
| --- | ---: |
| M5 bootstrap and serving | 8 |
| M6 cold-start cycles | 12 |
| M6 load and fallback tests | 15 |
| Reserve | 10 |

## Design

Everything runs inside one k3d cluster on the Studio, including the router.
That keeps internet delay out of TTFT and lets Prometheus scrape the router.

```text
client -> router -> llama.cpp (CPU, always 1 replica)
                 -> vLLM (T4, 0 or 1 replica)
router /metrics -> Prometheus -> KEDA -> vLLM Deployment
Git -> Argo CD -> all manifests
```

1. A request arrives while vLLM is at zero.
2. The router sends it to llama.cpp at once and counts it as demand.
3. KEDA scales vLLM from 0 to 1.
4. vLLM loads weights, starts and answers a warm-up request. Its readiness probe
   passes only after that.
5. New requests go to vLLM. Requests already on CPU finish on CPU.
6. After 5 quiet minutes KEDA scales vLLM back to 0.

### The router

Breakwater does not exist yet, so Berth ships a small stand-in: an async Python
service with an OpenAI-compatible API. Breakwater replaces it later. Keep the
HTTP contract and metric names stable, and add no features beyond this plan.

### Wake signal

vLLM has no metrics at zero replicas, so demand must come from the router.

- Scale on a **windowed increase** of requests, including those served by CPU.
  A raw counter stays positive forever and would block scale-down.
- Make the window longer than one scrape plus one KEDA poll. Otherwise one fast
  CPU reply can be missed.
- Export the counter at 0 on start-up. Prometheus cannot see an increase if the
  series first appears with the first request.
- Add a second trigger on requests in flight on the GPU, so an active stream is
  never cut by scale-down. Set a termination grace period as well.

Optional, only after M6: replace this with a KEDA external push scaler over gRPC.

### Rules

- Never move a running answer between backends.
- Leave `replicas` out of the vLLM manifest and have Argo CD ignore that field.
  Otherwise Argo CD undoes KEDA's scaling.
- Cap CPU fallback prompts at 512 tokens and limit concurrency to 2, or to 1
  if the T4 machine's CPU needs it (D18). Beyond that, return 503 with `Retry-After`. These requests
  still count as demand.
- Cap CPU answers at 256 tokens, so one long answer cannot hold a slot. A longer
  `max_tokens` is lowered to 256 and the answer ends with `finish_reason: length`.
- Return 400, and do not count demand, for a malformed request or one that does not
  fit the GPU model either: prompt plus requested output over 4,096 tokens. That
  context limit is provisional until M5 sets vLLM's.
- Use the same chat template and the same thinking setting on both backends.
  Qwen3 can emit thinking tokens, which would distort TTFT and quality results.

## Defaults (confirmed 2026-12-24)

| Item | Default |
| --- | --- |
| GPU model | Qwen3-1.7B on vLLM, `--dtype float16` (T4 has no native bfloat16), thinking off |
| CPU fallback | Qwen3-0.6B, a smaller model than the GPU's, on llama.cpp with 2 CPUs and 1 slot (D18). 4-bit `Q4_K_M` from `unsloth/Qwen3-0.6B-GGUF`: Qwen's own GGUF repos only have Q8_0 |
| Fallback speed | On the T4 machine, p95 TTFT with 256-token prompts at 2 concurrent was 5.85 s (`bench/results/2026-12-25T174558-fallback-256`), so the router allows 1 (D18). At 1 there, 200 of 200 answered: p95 2.59 s (`bench/results/2026-12-28T095058-fallback-256`). p95 TTFT with 256-token prompts and 2 concurrent, on the CPU machine, four runs with 2 slots: 1.93 s (`bench/results/2026-12-25T0543-c72546b-fallback.json`), 1.93 s (`2026-12-25T0955-9701768`), 2.12 s (`2026-12-25T120923-fallback-256`) and 1.83 s (`2026-12-25T163310-fallback-256`). At 1 concurrent: 1.00 s (the last file). At 512 tokens: 4.12, 4.11 and 4.29 s (`2026-12-25T0554-c72546b`, `2026-12-25T1005-9701768`, `2026-12-25T121925-fallback-512`). The number to publish comes from the T4 machine, by the rule in D18 |
| Why not 1.7B | Too slow on 2 CPUs: p95 2.19 s at 1 concurrent and 8.87 s at 4 (`bench/results/2026-12-24T1130-69512b1-fallback.json`). Every result names the 0.6B model, and M6 measures its quality gap |
| Autoscaling | min 0, max 1, 300 s cooldown |

## Open risks

- **CPU and memory on the T4 machine (M5).** With llama.cpp at 2 CPUs, pods request
  2.75 of the 4 CPUs here, which leaves 1.25 CPUs for vLLM.
  vLLM needs CPU while it loads, and that is when the fallback is busiest. The T4 machine
  has 4 vCPUs too (`docs/verification/M5-machine.txt`), and vLLM starts there. How both
  behave together under traffic is not measured yet.
- **A slow cold start can defeat itself (M5).** After a single request, KEDA removes the
  pod again after about 360 s (the demand window plus the cooldown). If vLLM needs
  longer than that to become ready, the pod dies before it serves anything. The worst of
  three starts on the T4 took 227.88 s. D19 proposes a fix, not built.
- **A Prometheus outage can remove a busy pod.** If it lasts longer than the cooldown,
  KEDA may scale down in the middle of a stream. D17 proposes a fix, not built. Draining lets the stream finish, so the
  grace period matters as much as the in-flight trigger.
- **A hung GPU server.** Handled and tested with the mock: after 30 s without any output the
  router gives up on the GPU, and a liveness probe restarts it (D13, D14). Whether 30 s is
  right for vLLM on a T4 is still unknown: a freeze has only run with the mock.
- **Stopping vLLM while it starts (M5).** It hung on the T4 and held the GPU for 600 s. The
  cause is not proven. The fix does not depend on the cause (D21). On the T4, pods stopped at five
  moments of the start were gone within 3.0 s (`bench/results/2026-12-28T075011-scale-stop`).
- **Draining delays the next wake (M5).** The T4 fits one pod, so a new one stays
  Pending until the old one has finished its last answer.
- **The T4 machine's CPU is slower.** It has no AMX, which speeds up prompt processing.
  D18's rule therefore set the limit to 1 request at a time.

## Layout

```text
berth/
  CLAUDE.md  PLAN.md  README.md  Makefile
  router/            service and tests
  mock_gpu/          OpenAI-compatible stand-in with a start-up delay
  versions.env       every version pin
  scripts/           studio-up and studio-down
  tests/             shell tests and the idempotency check
  images/            k3s-gpu Dockerfile, notes and the known-good original
  deploy/k3d/        cluster config
  deploy/platform/   Helm values for Prometheus, Grafana, KEDA and Argo CD
  deploy/smoke/      nvidia-smi pod, run by studio-up on the T4
  deploy/base/       llama.cpp, vLLM, router, ScaledObject
  deploy/overlays/   local (mock GPU), gpu (real vLLM)
  deploy/argocd/     Application manifests
  bench/             TTFT client, cold-start timer, load scripts, results/
```

## Milestones

### M1: one-command cluster (10 h, CPU)

`make studio-up` must:

1. Detect a CPU or T4 machine and pick the `local` or `gpu` overlay.
2. Create or reconcile the k3d cluster. On T4, use the `k3s-gpu` image and
   install the device plugin.
3. Install Prometheus, Grafana, KEDA and Argo CD at pinned versions.
4. Restore cached images and model weights from the Studio disk.
5. Wait for readiness. On T4, require one allocatable GPU and run an
   `nvidia-smi` smoke pod, then release the GPU.

Done when:

- [x] `make studio-down && make studio-up` gives a healthy cluster on CPU with no
      manual step
- [x] Running `make studio-up` twice in a row changes nothing

Every version is pinned in `versions.env`. k3s is v1.36 on both machines because
it is the newest release that both KEDA 2.21 and Argo CD 3.6 are tested on.

The T4 path is tested in M5. Until then `images/known-good` keeps the original
k3s-gpu Dockerfile (k3s v1.28.8, device plugin v0.15.0-rc.2). Use it with
`K3S_GPU_VARIANT=known-good make studio-up`.

### M2: CPU backend and router (12 h, CPU)

- llama.cpp server: one replica, CPU requests equal to limits.
- Router: `POST /v1/chat/completions` (streaming and not), `/healthz`, `/metrics`.
- Metrics: demand counter, in-flight per backend, backend chosen, TTFT, refusals.
- Pass streamed chunks through unbuffered. Cancel upstream when the client leaves.
- Run the fallback benchmark above and choose the model from it. Repeat it on the T4
  machine as the first step of M5, because its CPU may differ.

Done when:

- [x] The official OpenAI Python client works by changing only `base_url`
- [x] Tests cover streaming, cancellation, over-long prompts and overload
- [x] The fallback model is chosen from a saved result file

### M3: scale to zero with a mock GPU (12 h, CPU)

- `mock_gpu` waits 90 s before it is ready and sits behind the same Service name
  as vLLM.
- Add the ScaledObject with both triggers.

Done when:

- [x] A single request that finishes on CPU in under a second still wakes the GPU pod (from
      M5 on, the check asks for less than one 5 s scrape interval, see D20)
- [x] 10 cold-warm-cold cycles run and every admitted request finishes on the
      backend it started on
- [x] A stream longer than the cooldown is not cut
- [x] With no traffic the pod returns to zero and stays there

Results: `bench/results/2026-12-25T0648-af3e019-scale-cycles.json` (60 s cooldown) and
`bench/results/2026-12-25T0751-82f16c4-scale-full.json` (300 s, as shipped). All 10 cycles
started a new pod. Five began with no pod at all; in the other five the first request came
while the old pod was still draining, to test that too. These numbers describe KEDA and the
router. The mock's start-up time is made up.

### M4: GitOps and faults (8 h, CPU)

- Argo CD deploys every cluster change from Git, including model settings.
- Faults: kill the GPU pod under load, make its start-up fail, stop KEDA.
- Grafana dashboard: replicas, backend used, TTFT.

Done when:

- [x] A Git commit alone changes a running setting
- [x] New requests are answered from CPU in all three faults
- [x] Streams lost when the GPU pod is killed are counted and reported

Results: `bench/results/2026-12-25T0901-70c2e86-faults.json`, `docs/verification/`. Measured
with the mock GPU and two clients sending new requests, which is all the CPU can take. A
crash cut off 10 of 10 running requests and a pod deletion 8 of 10. A third client gets
503s during a fault. KEDA was stopped with the GPU at zero, not while warm.

### M5: real vLLM on the T4 (8 h, at most 8 T4-hours)

- First T4 step: record the CPU model, CPU count and memory, then run
  `make bench-fallback`: 2 concurrent, then 1. Record both and go on to vLLM whatever the
  result. If p95 at 2 concurrent is 2.5 s or less, keep 2 and publish that number. If it is
  higher, switch to 1. This rule was fixed before any T4 result (D18).
- If M3's checks have not started after 3 hours, save, push and stop. Finish in a second
  session.
- Pin the vLLM image, request `nvidia.com/gpu: 1`, and set the context limit, GPU
  memory share and served model name.
- Time each cold-start phase: KEDA reaction, scheduling, image pull, weight load,
  engine start, warm-up.

Done when:

- [x] `make studio-up` recovers the cluster after CPU to T4 and T4 to CPU, with no
      manual `kubectl`
- [x] M3's checks pass against real vLLM

Results: `STATUS.md`. The two switches: `docs/verification/M5-B-studio-up.txt` (CPU to T4) and
`docs/verification/M5-B-back-on-cpu.txt` (T4 to CPU).

### M6: benchmarks (8 h hands-on, at most 27 T4-hours)

Changed by the owner on 2026-12-28. [bench/M6_PLAN.md](bench/M6_PLAN.md) fixes every metric, sample
size and rule before anything is measured.

- **Part A, on CPU:** check every number in the docs, write the plan, build and rehearse the scripts.
- **Part B, on the T4, at most 3 hours:** 5 cold starts by stage, and throughput with p99 time to first
  token at 1, 2, 4 and 8 concurrent, as the system is now. Then stop and show where the time goes.
- **Part C, only after the owner's OK:** fixes, cheapest first, one at a time, each measured before
  and after. Then 20 cold starts on the final design, the CPU fallback, the quality gap and the cost.

Compared with the first version of this plan: 1 to 8 concurrent instead of 1 to 64, 1,000 requests
at 8 concurrent and 300 at the other levels instead of 1,000 everywhere, and 200 fallback requests instead of 1,000.

Done when:

- [ ] Every published number comes from one `make bench-*` command and a file in `bench/results`
- [ ] The owner has seen the stages of Part B and chosen the changes of Part C
- [x] 20 cold starts have run on the final design
- [ ] An independent review has checked the numbers

### M7: README (3 h)

Summary, diagram, quickstart, results table and limitations. The limitations must say that the CPU answers one
request at a time during a cold start and refuses a second one with a 503 (owner, 2026-12-28).

## Resume claims

Letters stay as placeholders until a file in `bench/results` supports them.

- Held p95 time to first token at F s with the GPU pod scaled to zero, versus an
  S s median GPU cold start, by serving from a smaller warm 4-bit model on CPU
  while KEDA scales up the vLLM pod.
- Served [model] with vLLM on a T4 inside k3s and llama.cpp on CPU, with KEDA
  scaling the GPU deployment from zero on gateway demand and Argo CD applying
  every change from Git.
- Sustained T output tokens/s at N concurrent requests with L ms p99 time to
  first token.

Wording limits:

- Say "GPU **pod** scaled to zero". The Studio keeps billing, so never claim that
  GPU cost falls to zero.
- Do not name Breakwater until it has replaced the router and M6 test 2 has been
  run again.
- The fallback is Qwen3-0.6B, so say "smaller model", never "copy of".
