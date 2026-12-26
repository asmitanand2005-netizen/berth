# Status

Read this first after a restart. Last update: 2026-12-26, after the CPU work for the second T4 session.

- **M1 to M4:** done. **M5:** steps 1 to 6 of `docs/M5_RUNBOOK.md` ran on the T4 on 2026-12-25.
- **Next:** step 7 in a second T4 session. Follow "A second session" in the runbook.
- **M5's two boxes in PLAN.md stay open.** The checks against real vLLM have not run. The way back to
  CPU worked on 2026-12-26, but only a later rebuild has saved output, and the T4 session needed one
  manual `kubectl`.

## Fixed on CPU since the first session

| Problem | Now | Evidence |
| --- | --- | --- |
| A vLLM pod stopped while starting held the GPU for 600 s | A server that has never answered is killed. The mock, made to ignore the signal, was gone after 1.3 and 2.5 s, and still there after 150 s without the fix | `2026-12-26T140850-scale-stop`, before: `2026-12-26T122041-scale-stop` |
| A new cluster started a GPU pod without traffic | `studio-up` creates the Deployment at zero | `docs/verification/M5-back-on-cpu.txt` |
| The 240 s line was close to the worst start, 227.88 s | 300 s. One request and a 311 s start were fine with KEDA | `2026-12-26T135536-cold`, D19 |
| Image import over its 8 minutes | Limit 20 minutes. Not made faster | runbook, step 4 |
| Step 7 was planned with a 90 s start | Rehearsed with 228 s: 705 requests, none cut off, moved or failed. A cycle takes about 400 of 450 s | `2026-12-26T131334-scale-cycles` |
| `test-faults` needed two CPU slots | Two clients, one slot: an answer or a justified 503, never a hang | `2026-12-26T143348-faults` |

An independent reviewer read everything since `7cdba8d` twice. No blocker. What it found is fixed.

## What is still unknown

- **Why vLLM hung on the T4.** Not proven (D21). The fix does not depend on the cause, but nobody
  has seen it free a real GPU. `make test-stop` tests that first.
- **Whether vLLM starts more slowly while the CPU model is busy.** A cycle has about 290 s for the
  start. Stop if the first cycle needs more than 270 s.
- **The CPU fallback at 1 at a time on the T4 machine:** 50 of 200 requests so far, p95 2.80 s.
- **Time:** about 154 minutes for the session, 179 with the fallback. Both are estimates, and leave
  little or nothing for problems before a 3-hour stop.

## Results of the first T4 session

| Step | Result | Evidence |
| --- | --- | --- |
| 1. Machine | Tesla T4, driver 595.91.07, CUDA 13.2, 4 vCPUs (Xeon 8259CL, no AMX), 16.55 GB | `docs/verification/M5-machine.txt` |
| 2. Cluster without the GPU | healthy after 5 min 15 s | `docs/verification/M5-studio-up-local.txt` |
| 4. Real cluster | healthy, one GPU, `nvidia-smi` works in a pod | `docs/verification/M5-studio-up.txt` |
| 5. Cold starts of real vLLM | 3 of 3. Median 219.77 s, worst 227.88 s | `bench/results/2026-12-25T183653-cold` |
| 6. Second run, live checks | 143 items compared, none changed. Live and dashboard checks passed | `M5-idempotent.txt`, `M5-live.txt` |

Median time per phase: KEDA 7.3 s, imports and weights 78.7 s, engine start 123.7 s, warm-up 5.4 s.
Weights and image were on the disk. The Studio, the cluster and the image import are not included.

- **Step 3, the CPU fallback, is slow here and was not finished.** The owner stopped it after the
  requests at 2 at once.

  | At once | Answered | p50 | p95 | Max | File |
  | --- | --- | ---: | ---: | ---: | --- |
  | 2 | 200 of 200 | 3.88 s | **5.85 s** | 7.37 s | `2026-12-25T174558-fallback-256` |
  | 1, **partial** | 50 of 50 | 2.14 s | 2.80 s | 2.88 s | `2026-12-25T185625-fallback-256` |

  D18's rule therefore set the limit to 1 request and 1 slot. The number to publish at 1 needs 200
  requests and does not exist yet. The first run says `passed: false` because half of it was not run.
- **llama.cpp did recognise this CPU:** Cascade Lake build, AVX-512 VNNI on
  (`docs/verification/M5-llama-cpu.txt`). Nothing was tuned.
