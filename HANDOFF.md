# Handoff, 2026-12-28

M1 to M5 are done. M3's checks passed against real vLLM on the T4 on 2026-12-28, and
`make studio-up` rebuilt the cluster after both machine switches. [STATUS.md](STATUS.md) has the
T4 results. M6: part A is done on CPU. The GPU in every M3 and M4 result below is a mock that waits 90 s and then sends about 10 tokens a second. Those results show
that the scaling, routing and recovery work. They say nothing about a real GPU.

## Results

**CPU fallback** (Qwen3-0.6B `Q4_K_M`, 2 CPUs, 2 concurrent unless noted, time to first token)

| Prompt | Answered | p50 | p95 | Max | File |
| --- | --- | ---: | ---: | ---: | --- |
| 256 tokens | 200 of 200 | 1.49 s | 1.83 s | 2.81 s | [latest](bench/results/2026-12-25T163310-fallback-256/summary.json) |
| 256 tokens, **1 concurrent** | 200 of 200 | 0.77 s | 1.00 s | 1.21 s | [latest](bench/results/2026-12-25T163310-fallback-256/summary.json) |
| 256 tokens | 178 of 178, stopped early | 1.68 s | 2.12 s | 2.25 s | [M5 router](bench/results/2026-12-25T120923-fallback-256/summary.json) |
| 256 tokens | 200 of 200 | 1.06 s | 1.93 s | 2.02 s | [M4 stack](bench/results/2026-12-25T0955-9701768-fallback.json) |
| 256 tokens | 200 of 200 | 1.25 s | 1.93 s | 2.19 s | [M2 stack](bench/results/2026-12-25T0543-c72546b-fallback.json) |
| 512 tokens | 50 of 50 | 2.99 s | 4.29 s | 5.68 s | [M5 router](bench/results/2026-12-25T121925-fallback-512/summary.json) |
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

**The same checks again with the M5 code, in resumable pieces** (mock GPU, real probes)

- Faults: running requests lost were 10 of 10 in a crash, 8 of 10 in a deletion, and 10 of 10
  in a freeze, which is new. An earlier freeze run was interrupted on purpose, continued and
  [passed](bench/results/2026-12-25T110937-faults/summary.json) too, with 10 requests cut off by the interruption. All 583 new requests while the GPU was out were answered on
  CPU. [File](bench/results/2026-12-25T111309-faults/summary.json)
- [2 cycles and a drain](bench/results/2026-12-25T112603-scale-cycles/summary.json): 135 of
  135 requests finished where they started.
  [Long stream](bench/results/2026-12-25T114303-scale-long/summary.json) (141 s, 60 s cooldown)
  not cut. [Idle](bench/results/2026-12-25T132205-scale-idle/summary.json) at 300 s cooldown:
  stayed at zero for 10 minutes.
- [Cold start of the mock](bench/results/2026-12-25T133817-cold/summary.json): 2 of 2, worst
  106.37 s. This only tests the timer.

**GitOps:** a commit changed the running model's context size 63 s after the push. The
revert took 193 s. [Evidence](docs/verification/M4-git-commit.txt)

Runs that did not pass are kept in `bench/results`. Two were mistakes in the tests:
`0734-...-scale-full` asked for more tokens than fit, and `0851-...-faults` used three
clients for two CPU slots. `120923-fallback-256` missed the old 2 s limit. `174558-fallback-256`
was stopped by the owner halfway. `2026-12-26T122041-scale-stop` and `122349-scale-stop` show the pod that
did not stop, before the fix. `2026-12-26T123240-faults` was not finished.

## The five decisions that matter most

1. **A smaller model on CPU, not a copy** (PLAN.md). The 1.7B model needed 2.19 s (p95) even for
   one request at a time.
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

- **CPU takes one request at a time.** A second gets a 503, also during a fault. On the T4
  machine p95 at two was 5.85 s, over the 2.5 s of D18's rule. At one it was 2.59 s
  there (200 of 200, `2026-12-28T095058-fallback-256`), and it got slower during the run. At 512 tokens it was over 4 s at two on the faster CPU
  machine, and the router accepts prompts that long.
- **A start slower than about 360 s defeats itself.** KEDA removes the pod before it is ready.
  The worst of three measured cold starts was 227.88 s. In the ten cycles on the T4, the slowest
  first GPU answer came 234.85 s after the waking request. D19 proposes a fix, not built.
- **Why vLLM hung when it was stopped while starting is not proven** (D21). The fix kills it
  whatever the cause. On the T4, pods stopped at five moments of the start were gone within
  3.0 s. Only one of them had used GPU memory before, and each moment was tried once.
- **A frozen GPU server costs up to 30 s** for the requests it holds. They fail, and new ones
  go to CPU (D13). Both limits are still guesses: a freeze has only run with the mock.
- **The GPU probes start a Python process every 2 s** while the pod runs, which costs some CPU.
- **A Prometheus outage longer than the cooldown can scale down a busy pod** (D2). D17 proposes a fix, not built.
- **A request can be missed** if it is the first one after a router restart, before
  Prometheus has scraped it (D1).
- **The router can fail to connect to a healthy GPU pod.** It happened to 1 request of a rehearsal with
  the mock: 2 s without a connection, then a CPU answer. It did not come back in 2,700 more requests, and the
  cause is not known (`docs/verification/M6-rehearsal.txt`).
- **A stray `</think>`** in a CPU answer of the live checks came from the test: `ignore_eos` makes the
  model write on after its answer has ended. With it 2 of 30 answers had one, without it 0 of 30
  (`docs/verification/M6-think-tag.json`).
- **Not tested:** faults with real vLLM, KEDA stopped while the GPU is warm.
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

**M5**
1. The GPU pod takes over 200 s from the waking request to its first answer. What keeps it from
   being removed before it is ready, and when does that protection fail?
2. A stopped GPU pod is sometimes killed at once and sometimes given minutes. How does it decide,
   and why is "is it ready?" the wrong question?

## M5

Done in two T4 sessions, about 4.4 hours ([GPU_LOG](bench/GPU_LOG.md)). Results are in
[STATUS.md](STATUS.md), the commands and stop rules in [docs/M5_RUNBOOK.md](docs/M5_RUNBOOK.md).
The way back to CPU: [evidence](docs/verification/M5-B-back-on-cpu.txt).
