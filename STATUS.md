# Status

Read this first after a restart. Last update: 2026-12-29, after the independent review of M6 part C.

- **M1 to M5:** done. Both M5 boxes in PLAN.md are ticked. M5 used about 4.4 of its 8 T4-hours.
- **M6 part B:** measured, results below. Nothing in the system was changed.
- **T4 hours so far:** about 10.9, of which 6.5 (estimate) for M6 ([bench/GPU_LOG.md](bench/GPU_LOG.md)).
- **M6 part C, on CPU:** the three approved changes are built and tested with the mock (D23 to D25,
  `docs/verification/M6-C-cpu.txt`). The vLLM settings of changes 2 and 3 wait on `m6-change-2` and `m6-change-3`.
- **Part C is reviewed:** no blocker, three findings fixed (`docs/verification/M6-C-review.md`). `make test` on `main`
  and on both merged states: `docs/verification/M6-C-make-test.txt`.
- **Next:** session 1 on the T4, [docs/M6_RUNBOOK.md](docs/M6_RUNBOOK.md). Not before the owner's OK.

## Results of M6 part B

Cold starts, `2026-12-28T124448-cold`: 5 of 5. **Median 208.17 s, worst 233.92 s.** Largest stages
(medians): compile 54.64 s, warm-up and graph capture 41.53 s, Python imports 21.83 s.

Throughput, `2026-12-28T131218-throughput`, 256 prompt and 128 output tokens:

| Clients | Good requests | Tokens/s | p99 time to first token |
| ---: | --- | ---: | ---: |
| 1 | 300 of 300 | 60.7331 | 0.1332 s |
| 2 | 300 of 300 | 105.6848 | 0.174 s |
| 4 (headline) | 300 of 300 | 184.9673 | 0.2414 s |
| 8 | 938 of 1,000 | 289.4613 | none: too many failed requests |

- **8 clients cannot be the headline.** In its first block 61 requests were refused and 1 was answered
  by the CPU. At 13:12:52 UTC the router could not connect to the GPU pod once, and stopped using it for
  2.8 s (`docs/verification/M6-B-router-log.txt`). The other 7 blocks had no failure. The same warning
  appeared in the rehearsal on CPU. Why the connection failed is not known.
- The benchmark says `passed: true`. That means it measured what it claims, not that nothing failed.

## Back on CPU after the second T4 session

One `make studio-up`, no manual step. Evidence: `docs/verification/M5-B-back-on-cpu.txt`.

| Check | Result |
| --- | --- |
| Cluster built from nothing on the new machine | healthy after 3 min 13 s, exit code 0 |
| GPU pod before the first request | none running, none ever created. The node has no GPU |
| One request through the router | 200 from Qwen3-0.6B in 0.60 s |
| After it | KEDA woke the mock GPU pod, as it should. It was removed again without help, and the count was back at zero 6 min 10 s after the request |

The three KEDA pods each restarted once in their first seconds and then stayed up. Nobody
touched them, and the cause was not looked into.

The way to the T4 on the same day (`M5-B-studio-up.txt`) used the same command in three parts, to
keep the image import apart. No manual `kubectl` either.

## Results of the second T4 session

No code, test, limit or setting was changed. No piece was repeated or interrupted.

| Step | Result | Evidence |
| --- | --- | --- |
| 4. Rebuild | healthy, without a manual `kubectl` | `docs/verification/M5-B-studio-up.txt` |
| 6. Second run, live checks | 142 items compared, none changed. Both checks passed | `M5-B-idempotent.txt`, `M5-B-live.txt` |
| 7. `test-stop` | 6 of 6. Stopped 3, 20, 35, 50 and 120 s after the start, the pod was gone after 1.7 to 3.0 s. A running answer arrived in full, 75.5 s after the stop | `2026-12-28T075011-scale-stop` |
| 7. `test-scale` | 10 cycles and a drain. 1,854 requests: 626 admitted (565 CPU, 61 GPU), 1,228 refused with 503, none cut off, moved or failed | `2026-12-28T081630-scale-cycles` |
| 7. `test-scale-long` | 16 of 16 answers of about 361 s, none cut off, at a 60 s cooldown | `2026-12-28T092835-scale-long` |
| 7. `test-scale-idle` | to zero 360.59 s after the last request, still at zero after 603.3 s | `2026-12-28T093447-scale-idle` |
| CPU fallback, 1 at a time, 256 tokens | 200 of 200. p50 1.93 s, **p95 2.59 s**, max 3.23 s | `2026-12-28T095058-fallback-256` |

First GPU answer after the waking request, 10 cycles: median 204.74 s, worst 234.85 s.

What this does not show:

- **GPU memory was in use before only one of the five stops during start-up**, the one at 120 s
  (4,315 MiB, then 0). At 3 to 50 s it was still 0. Each moment was tried once, and why vLLM hung
  in the first session is still not proven.
- The cycles and long answers used a 60 s cooldown. Only the idle check used the 300 s in Git.
- **The refusals are mostly the test's own doing:** two clients share one CPU slot, and the refused
  one asks again every second. They are not a refusal rate for real traffic.
- **The fallback got slower during its run:** p95 per piece 2.14, 2.09, 2.74, 2.62 and 2.74 s. The
  cause is not known.
- The CPU model's streamed answer in `M5-B-live.txt` contains a stray `</think>` although thinking
  is off. Explained since: the test sends `ignore_eos`, which makes the model write on after its
  answer has ended (`docs/verification/M6-numbers.md`).
- Faults (crash, freeze, failed start) have only run with the mock.

## Fixed on CPU since the first session

| Problem | Now | Evidence |
| --- | --- | --- |
| A vLLM pod stopped while starting held the GPU for 600 s | A server that has never answered is killed. The mock, made to ignore the signal, was gone after 1.3 and 2.5 s, and still there after 150 s without the fix | `2026-12-26T140850-scale-stop`, before: `2026-12-26T122041-scale-stop` |
| A new cluster started a GPU pod without traffic | `studio-up` creates the Deployment at zero | `docs/verification/M5-back-on-cpu.txt` |
| The 240 s line was close to the worst start, 227.88 s | 300 s. One request and a 311 s start were fine with KEDA | `2026-12-26T135536-cold`, D19 |
| Image import over its 8 minutes | Limit 20 minutes. Not made faster | runbook, step 4 |
| Step 7 was planned with a 90 s start | Rehearsed with 228 s: 705 requests, none cut off, moved or failed. A cycle took 368 and 371 s of its 450 s | `2026-12-26T131334-scale-cycles` |
| `test-faults` needed two CPU slots | Two clients, one slot: an answer or a justified 503, never a hang | `2026-12-26T143348-faults` |

An independent reviewer read everything since `7cdba8d` twice. No blocker. What it found is fixed.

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

  D18's rule therefore set the limit to 1 request and 1 slot. The full run at 1 is in the second session, above. The first run says `passed: false` because half of it was not run.
- **llama.cpp did recognise this CPU:** Cascade Lake build, AVX-512 VNNI on
  (`docs/verification/M5-llama-cpu.txt`). Nothing was tuned.
