# Status

Read this first after a restart. Last update: 2026-12-25, 19:05 UTC, end of the first T4 session.

- **M1 to M4:** done. **M5:** steps 1 to 6 of `docs/M5_RUNBOOK.md` ran on the T4. Step 7 did not.
- **vLLM works on the T4.** It loads Qwen3-1.7B and answers through the router.
- **M5's two boxes in PLAN.md stay open:** the way back to CPU and M3's checks are not done.
- **Next, on CPU:** the first list under "What step 7 needs".

## What passed

| Step | Result | Evidence |
| --- | --- | --- |
| 1. Machine | Tesla T4, driver 595.91.07, CUDA 13.2, 4 vCPUs (Xeon 8259CL, no AMX), 16.55 GB | `docs/verification/M5-machine.txt` |
| 2. Cluster without the GPU | healthy after 5 min 15 s | `docs/verification/M5-studio-up-local.txt` |
| 4. Real cluster | healthy, one GPU, `nvidia-smi` works in a pod | `docs/verification/M5-studio-up.txt` |
| 5. Cold starts of real vLLM | 3 of 3. Median 219.77 s, worst 227.88 s | `bench/results/2026-12-25T183653-cold` |
| 6. Second run, live checks | 143 items compared, none changed. Live and dashboard checks passed | `M5-idempotent.txt`, `M5-live.txt` |

Median time per phase: KEDA 7.3 s, imports and weights 78.7 s, engine start 123.7 s, warm-up 5.4 s.
Weights and image were on the disk. The Studio, the cluster and the image import are not included.

## What failed or is incomplete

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
- **vLLM hung when it was stopped while starting.** A new Deployment begins with one pod, KEDA
  removed it after about a minute, and it then held the GPU until its 600 s grace period ran out.
  Until it is gone, no new pod can start. Log: `M5-vllm-stuck-while-terminating.txt`.
  Not fixed. The cause inside vLLM is not known.
- **The image import took 14 min 51 s,** over the runbook's 8 minutes. That includes pulling two
  small images, which are on the disk now.
- **Fixed:** `studio-up` lost the output of the GPU smoke test (`kubectl logs --filename` does not
  exist). The fixed version ran once and showed the T4.

## What step 7 needs

On CPU first:

1. Finish "recovers after T4 to CPU": `time make studio-up 2>&1 | tee docs/verification/M5-back-on-cpu.txt`.
2. Decide how to stop a pod that is still starting. Otherwise every new T4 cluster loses about
   10 minutes of GPU time to the hang above.
3. Check the time limits of step 7's pieces. They were rehearsed with a mock that starts in 90 s,
   and vLLM needs about 220 s. A cycle took 271 s then, so about 400 s is likely (an estimate),
   and a piece is stopped at 450 s. The drain piece has a cold start before it and one inside it.
4. Update PLAN.md, HANDOFF.md and the runbook: limit 1, the import time, "nothing has run on a T4".

Then, in a second T4 session, follow "A second session" in the runbook: steps 1, 4, 6, 7, 8.
Allow about 15 minutes for the image import. All 17 pieces of step 7 are still to do.

Cold starts are only 12 s under the 240 s rule. KEDA gives up after about 360 s, so they fit today.
