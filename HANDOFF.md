# Handoff, 2026-12-25

M1 to M4 are done and on `main`, all on the CPU machine. The GPU in every M3 and M4 result
is a mock that waits 90 s and then sends about 10 tokens a second. Those results show
that the scaling, routing and recovery work. They say nothing about a real GPU.

## Results

**CPU fallback** (Qwen3-0.6B `Q4_K_M`, 2 CPUs, 2 concurrent, time to first token)

| Prompt | Answered | p50 | p95 | Max | File |
| --- | --- | ---: | ---: | ---: | --- |
| 256 tokens | 200 of 200 | 1.06 s | 1.93 s | 2.02 s | [M4 stack](bench/results/2026-12-25T0955-9701768-fallback.json) |
| 256 tokens | 200 of 200 | 1.25 s | 1.93 s | 2.19 s | [M2 stack](bench/results/2026-12-25T0543-c72546b-fallback.json) |
| 512 tokens | 50 of 50 | 3.86 s | 4.11 s | 4.35 s | [M4 stack](bench/results/2026-12-25T1005-9701768-fallback.json) |
| 512 tokens | 50 of 50 | 2.14 s | 4.12 s | 4.14 s | [M2 stack](bench/results/2026-12-25T0554-c72546b-fallback.json) |

**Scale to zero** (mock GPU)

- 10 cycles with a 60 s cooldown: 503 requests, 424 on CPU and 79 on the GPU. None was
  refused, cut off or moved. Five cycles began with no pod; in the other five the first
  request came while the old pod was draining.
  [File](bench/results/2026-12-25T0648-af3e019-scale-cycles.json)
- One cycle at the real 300 s cooldown: a 383 s stream was not cut, the pod went 301 s
  after it ended and stayed away for 10 minutes.
  [File](bench/results/2026-12-25T0751-82f16c4-scale-full.json)

**Faults** (mock GPU, two clients sending new requests)
[File](bench/results/2026-12-25T0901-70c2e86-faults.json)

| Fault | Running requests lost | New requests while the GPU was out |
| --- | --- | --- |
| GPU server crashes | 10 of 10 | 124 of 124 answered on CPU |
| GPU pod deleted | 8 of 10 | 121 of 121 answered on CPU |
| GPU start-up keeps failing | none running | 105 of 105 answered on CPU |
| KEDA stopped, GPU at zero | none running | 88 of 88 answered on CPU |

**GitOps:** a commit changed the running model's context size 63 s after the push. The
revert took 193 s. [Evidence](docs/verification/M4-git-commit.txt)

Two failed runs are kept in `bench/results`. Both were mistakes in the tests:
`0734-...-scale-full` asked for more tokens than fit, and `0851-...-faults` used three
clients for two CPU slots.

## The five decisions that matter most

1. **A smaller model on CPU, not a copy** (PLAN.md). The 1.7B model missed the 2 s limit.
2. **Wake on a windowed increase, stay up on requests in flight** (D1). The first notices a
   fast CPU answer, the second protects a long one.
3. **Fail readiness first, then shut down** (D5). Kubernetes keeps sending new requests to
   a terminating pod for as long as it is ready. This also saved a stream when KEDA
   scaled down during a Prometheus outage (D2).
4. **Argo CD manages everything except itself** (D6). My reviewer preferred less. Their
   main objection was a chart that changes on every render, and a test showed the fix.
5. **Argo CD ignores the replica count, without `RespectIgnoreDifferences`** (D10). KEDA
   owns that field.

## Known weaknesses

- **The fallback passes by 0.07 s.** Another CPU can fail it. At 512 tokens p95 is over
  4 s, and the router accepts prompts that long.
- **CPU takes two requests at a time.** A third gets a 503, also during a fault.
- **A frozen GPU server is not handled.** Two requests sent just before the router noticed
  never got an answer.
- **A Prometheus outage longer than the cooldown can scale down a busy pod** (D2).
- **A request can be missed** if it is the first one after a router restart, before
  Prometheus has scraped it (D1).
- **Not tested:** anything on a T4, a real machine switch, KEDA stopped while the GPU is warm.
  The dashboard's queries were checked, but nobody has looked at it in a browser.
- **`studio-up` needs GitHub** and the chart repositories, not only the Studio disk.

## Interview questions

**M1**
1. `helm upgrade --install` is meant to be repeatable. Why does `studio-up` not just run it
   every time?
2. The cluster can vanish at any moment. What lives outside it, and how do you know that a
   rebuild gives the same thing?

**M2**
1. Why does a 503 count as demand and a 400 not? What goes wrong if you swap them?
2. Why measure time to the first nonempty token and not to the first chunk?

**M3**
1. A request is answered on CPU in 0.2 s. Follow the signal until the GPU pod starts. Where
   could it get lost?
2. Why was a plain `preStop: sleep` not enough to drain the pod?

**M4**
1. KEDA and Argo CD both want to control the same Deployment. How do they not fight?
2. Every stream was lost in the crash. Why not restart them on CPU?

## M5

### Before the T4 session, on CPU

The gpu overlay has no vLLM yet, so `make studio-up` would fail on a T4 today. First:

1. Add the vLLM Deployment to `deploy/overlays/gpu`: pinned image, one GPU, `--dtype float16`,
   context limit, GPU memory share, model name, a liveness probe and the same drain as the
   mock. Its readiness must depend on a real answer. Set `GPU_MODEL` in the overlay.
2. Archive the image and the Qwen3-1.7B weights on the Studio disk. vLLM's current image
   is about 12 GB to download, and 344 GB are free.
3. Adapt `tests/scale.py`. It expects the mock's name and its pod label. A real GPU will
   probably write 4,096 tokens in under 300 s, so the long-stream check needs a short
   cooldown.
4. Run `make test` and `kubectl kustomize deploy/overlays/gpu`, then push.

### On the T4

**You switch the machine by hand.** These commands exist today; step 6 needs the changes above.

```sh
cd ~/berth && git switch main && git pull --ff-only
# 1. Record the machine
{ lscpu; nproc; free -h; nvidia-smi; } | tee docs/verification/M5-machine.txt
# 2. Build the cluster, including the nvidia-smi check
time make studio-up
# 3. The fallback on this CPU. Stop here if p95 is 2 s or more
make bench-fallback ARGS="--runs 0.6B:2:2 --prompt-tokens 256 --requests 200"
make bench-fallback ARGS="--runs 0.6B:2:2 --prompt-tokens 512 --requests 50"
# 4. A second run must change nothing
tests/idempotent.sh
# 5. The CPU path and the dashboard
make test-live
# 6. M3's checks against real vLLM
make test-scale
make test-scale-full
# 7. Save everything, then switch back to CPU by hand
git add -A bench/results docs && git commit -m "Save the first T4 results" && git push
```

Back on CPU, run `make studio-up` again: that is the other half of the recovery check.

### Expected T4-hours

| Step | Hours | Based on |
| --- | ---: | --- |
| First `studio-up` | 0.5 | a guess: 3 minutes here, but the T4 images are untested |
| Fallback benchmark | 0.25 | 811 s measured here |
| Idempotency, live checks | 0.1 | a few minutes here |
| 10 scaling cycles | 0.75 to 1.5 | 2,731 s here with a 90 s start; real vLLM is probably slower |
| Full cycle | 0.4 | 1,389 s measured here |
| Fixing what breaks | 1 to 2 | a guess |
| **Total** | **3 to 4.75** | the limit in PLAN.md is 8 |

If the first `studio-up` is not healthy after an hour, save the logs, switch back and
work on it on CPU.
