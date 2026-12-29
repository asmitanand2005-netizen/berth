# Status

Read this first after a restart. Last update: 2026-12-29, after session 2 of M6 part C.

- **M1 to M5:** done. Both M5 boxes in PLAN.md are ticked. M5 used about 4.4 of its 8 T4-hours.
- **M6 part B:** measured, results below. Nothing in the system was changed.
- **T4 hours so far:** about 15.8, of which 11.4 for M6 (6.5 of them an estimate) ([bench/GPU_LOG.md](bench/GPU_LOG.md)).
- **M6 part C, on CPU:** the three approved changes are built and tested with the mock (D23 to D25,
  `docs/verification/M6-C-cpu.txt`). All three are on `main` since session 1.
- **Part C is reviewed:** no blocker, three findings fixed (`docs/verification/M6-C-review.md`). `make test` on `main`
  and on both merged states: `docs/verification/M6-C-make-test.txt`.
- **M6 part C, session 1:** done, results below. Its open point, `test-stop` with change 3, passed in session 2.
- **M6 part C, session 2:** all steps ran. Change 3 is kept. **The quality run failed its check**, results below.
  Its T4 hours are not in the total above until the switch back is logged.
- **Next, on CPU:** log the end of the T4 session, the owner's decision on the quality run, then the independent
  review of the numbers and the cost.

## Results of M6 part C, session 2

The final design, with changes 1, 2 and 3. 2026-12-29, all files in `bench/results`.

| Step | Result | File |
| --- | --- | --- |
| `test-stop` | **passed**, 6 of 6. Stopped 3 to 70 s after the start, the pod was gone after 1.8 to 3.4 s. The running answer arrived in full | `2026-12-29T131716-scale-stop` |
| 20 cold starts | 20 of 20. **Median 105.53 s, worst 107.15 s** | `2026-12-29T134105-cold` |
| Throughput | 1,900 of 1,900 good. **Headline: 8 clients, 298.6418 tokens/s, p99 time to first token 0.4073 s** | `2026-12-29T145148-throughput` |
| CPU fallback, 1 at a time | 200 of 200. p50 2.3762 s, **p95 2.994 s**, max 3.7322 s | `2026-12-29T152245-fallback-256` |
| Quality, 200 questions | **FAILED its check.** Correct: CPU 28.5%, GPU half 76% | `2026-12-29T154828-quality` |

- **Quality: the CPU model answered 2 of the 200 GPU questions.** From 15:50:51 UTC the router's connections to the GPU
  pod timed out. Three health checks in a row failed, so it used the CPU for about 1.6 s
  (`docs/verification/M6-C2-router-log.txt`). Why the connections time out is still not known. Change 1 makes this rarer
  but does not remove it.
- Without those 2 questions, calculated afterwards and not part of the plan: CPU 28.28%, GPU 76.26% of 198
  (`docs/verification/M6-C2-quality-without-2.json`). The run was not repeated. How to publish it is the owner's decision.
- **The fallback was slower than the baseline** of 2026-12-28 (p95 2.59 s), in all 5 pieces. The cause is not known.
- The median cold start is higher than in the 5 starts of session 1 (100.67 s). KEDA reacted in a median of 9.41 s,
  against 4.55 s there.

## Results of M6 part C, session 1

One change at a time, each judged by the rules fixed before (bench/M6_PLAN.md, section 5).

| | Cold starts, median of 5 | 8 clients, good requests | Tokens/s | p99 time to first token |
| --- | ---: | --- | ---: | ---: |
| Part B | 208.17 s | 938 of 1,000 | 289.4613 | none |
| Change 1: connection retry | not measured | 1,000 of 1,000 | 298.7506 | 0.4408 s |
| Change 2: compile cache | 111.16 s, worst 116.35 s | 1,000 of 1,000 | 298.8294 | 0.4019 s |
| Change 3: fixed KV cache size | **100.67 s**, worst 101.52 s | 1,000 of 1,000 | 298.7556 | 0.4031 s |

Files: `2026-12-29T084623-cold` and `T095558-cold`, `2026-12-29T074741-throughput`, `T090911-throughput` and
`T101356-throughput`, in this order.

- **The retry was needed.** With change 1 the router failed to connect 6 times and with change 2 3 times, warm-up
  included. Each was tried once more and no request was lost. With change 3 there was no failure. The cause is still
  not known.
- **About half of change 3's gain is not its own.** KEDA reacted in a median of 4.55 s, against 9.52 s in the run of
  change 2. Without KEDA's part the medians are 203.58, 101.60 and 96.31 s. All 5 starts of change 3 are still faster
  than all 5 of change 2.
- With change 2 one request waited 1.3266 s for its first token. No rule covers the maximum.
- **The piece `fill-the-cache` did not fill the cache.** The roll-out had already done it
  (`docs/verification/M6-C-cache-fill.md`). It was a cached start of 106.99 s and is not counted.
- No start reached the 7 GiB memory limit. The highest peak was 5,548,335,104 bytes, in the pod that filled the cache.
- **Tests.** `test-stop`, one cycle of `test-scale` with its drain, and `test-live` passed for changes 1 and 2. For
  change 3 the cycle and `test-live` passed, and **`test-stop` failed** (`2026-12-29T103619-scale-stop`, unfinished):
  the stop at 95 s needs a pod that has never answered, and this one already had. It was gone after 17.5 s and the GPU
  memory was free. The stops at 3, 20, 35 and 50 s passed. The stop during an answer did not run, because the session
  stops at a failed test.
- **So changes 1 and 2 are kept, and change 3 is open.** Decided by the owner on 2026-12-29: the last stop moves to
  70 s, because pods were ready 90.2 to 96.0 s after their container started. `test-stop` runs again at the start of
  session 2, with the stop during a running answer. The failed run stays on record (D25).
- 5 starts per change decide if it is kept. The number to publish comes from the 20 starts of session 2.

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
