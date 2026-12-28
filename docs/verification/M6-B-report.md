# M6 Part B report, 2026-12-28

Written on the CPU machine from the saved results. No benchmark was run for it. The throughput table was
recomputed from the raw request records and matches `summary.json`.
**The owner approved changes 1, 2 and 3 of Part C on 2026-12-28. The answers are below.**

## Cold start: 5 of 5 succeeded

**Median 208.17 s, worst 233.92 s.** In order: 233.92, 217.99, 207.22, 207.40 and 208.17 s.

| Stage | Median | Worst |
|---|---:|---:|
| KEDA reaction | 4.59 s | 9.32 s |
| Scheduling and image (already cached) | 0.69 s | 0.95 s |
| Python imports | 21.83 s | 24.17 s |
| Read config | 15.77 s | 19.53 s |
| Start engine process | 18.30 s | 18.92 s |
| Start GPU worker | 6.73 s | 7.56 s |
| Build model | 6.90 s | 7.77 s |
| Load weights | 11.84 s | 14.37 s |
| Finish model | 5.57 s | 6.29 s |
| **Compile** | **54.64 s** | 54.95 s |
| Measure memory | 16.77 s | 17.82 s |
| **Warm-up and graph capture** | **41.53 s** | 42.56 s |
| Finish engine | 2.17 s | 3.10 s |
| Server start | 1.89 s | 2.19 s |
| Warm-up request and readiness | 4.62 s | 7.17 s |
| Until the router uses it | 0.92 s | 1.69 s |

Stage medians do not add up exactly to the median total. Studio start, cluster start and image import are
not included. Source: `bench/results/2026-12-28T124448-cold`.

## Throughput and time to first token (TTFT)

256 prompt tokens and 128 output tokens per request.

| Clients | Succeeded | Tokens/s | TTFT p50 | TTFT p99 | TTFT max |
|---:|---:|---:|---:|---:|---:|
| 1 | 300 of 300 | 60.73 | 0.063 s | 0.133 s | 0.169 s |
| 2 | 300 of 300 | 105.68 | 0.107 s | 0.174 s | 0.242 s |
| **4 (headline)** | 300 of 300 | **184.97** | 0.170 s | **0.241 s** | 0.252 s |
| 8 | **938 of 1,000** | 289.46 | 0.237 s | **none** | none |

- With 300 requests, p99 is only the 4th worst request, so it is rough.
- Failed requests count as infinitely slow, so 8 clients has no p99 and cannot be the headline.

Source: `bench/results/2026-12-28T131218-throughput`.

## Failed or missing

- **62 failed requests, all in the first 8-client block:** 61 got a 503 and 1 was answered by the CPU. The
  other 7 blocks had no failures.
  - One GPU connection hit the router's 2 s timeout. The router then sent all new requests to the CPU for
    2.8 s (`M6-B-router-log.txt`).
  - The CPU has one slot, and the clients retried immediately. All 61 refusals were sent within about 0.6 s.
  - The cause is unknown. A slow DNS lookup is one possibility, because the router opens a new connection for
    every request. The same warning appeared in the CPU rehearsal.
- **Memory:** start 1 peaked at exactly the 7 GiB container limit. Nothing restarted. How much of that was
  file cache is not known.
- **Not measured yet, as planned:** 20 starts on the final design, the final fallback run, the quality gap
  and the cost.

## T4 hours

| Session | Hours |
|---|---:|
| M5, first | about 1.5 |
| M5, second | about 2.9 |
| M6 Part B, until the results were pushed at 13:45 | about 1.6 |
| **Total until 13:45** | **about 6.0** |

**Closed since, as an estimate of 6.5 hours** (`bench/GPU_LOG.md`). The CPU machine booted at 18:39 UTC. If the T4 ran
until then, Part B took about 6.5 hours and the total is about 10.9. The bill has the real end time.

## Proposed Part C, cheapest first

Savings are upper limits from the stage times, not predictions.

| # | Change | Could save at most | T4 time | Main risk |
|---:|---|---|---:|---|
| 1 | Router: retry a failed GPU connection before using the CPU, and do not drop the GPU for everyone after one failure | Targets the 62 failures, not start time | about 0.2 h | A GPU that is really down is noticed slightly later |
| 2 | Keep vLLM's compile cache on the Studio disk; today it is lost with each pod | 54.64 s | about 1.3 h | A changed model, config or vLLM version compiles again |
| 3 | Set the KV cache size with `--kv-cache-memory`, to skip measuring memory | 16.77 s | about 1.3 h | Out of memory if free GPU memory changes |
| 4 | Capture fewer CUDA graph sizes; the default is 51, up to 512 | about 9 s of capture in the final pass | about 1.3 h | Slower prompts at sizes that were not captured |

- **Final measurements:** about 3.1 h, including a guessed 20 minutes for quality.
- **Total for 1 to 3:** about 7 h with two session set-ups, or about 3.9 credits at 0.55 an hour. Change 4 adds
  about 1.3 h.
- **Recommendation:** 1, 2 and 3. About 30 s of the warm-up stage is not graph capture and is not explained yet.
- **Not proposed:** `--enforce-eager`. It would start faster but could cost throughput, and the v0.32.0 docs
  disagree on what it disables.

Two additions to `bench/M6_PLAN.md` are needed before any new run, if the owner agrees:

1. **Change 1 has no keep rule.** Proposed: a CPU test where the first connection fails and the GPU still
   answers, plus at most 10 failures in 1,000 requests at 8 clients on the T4.
2. **Change 2 needs one uncounted start** to fill the cache before its 5 measured starts. That start is
   reported too.

## Questions for the owner

All answered on 2026-12-28.

1. **When did the T4 session end?** About 1.6 h if at 13:45, about 6.5 h if it ran until the CPU machine
   booted at 18:39.
   - Answer (2026-12-28): Still running at 17:25 UTC (`nvidia-smi`), CPU machine booted at 18:39. Log about 6.5 h, as an estimate.
2. **Which changes are approved?** Suggested: 1, 2 and 3, one at a time.
   - Answer (2026-12-28): Changes 1, 2 and 3, one at a time. Not 4.
3. **Is about 137 s still an acceptable cold start?** That is the best case if changes 2 and 3 save their full
   stages (208.17 - 54.64 - 16.77 s). It is not a prediction. Suggested: accept, and publish what is measured.
   - Answer (2026-12-28): Yes. Publish whatever is measured.
4. **Is one CPU request at a time acceptable during a cold start?** A second one gets a 503. Suggested: keep
   it and say so in the README, because p95 at two was 5.85 s.
   - Answer (2026-12-28): Yes, keep one at a time and say so in the README.
5. **Is this keep rule for change 1 accepted?** A CPU test where the first connection fails and the GPU still
   answers, plus at most 10 failures in 1,000 on the T4.
   - Answer (2026-12-28): Yes. Also log which step failed (DNS or connect) and count every retry in the results, so a retry cannot hide the problem.
6. **May change 2 have one uncounted start to fill the cache?** It would be reported separately.
   - Answer (2026-12-28): Yes, one, reported separately. Also check memory against the 7 GiB limit and that a half-written cache is handled.
7. **Is 0.55 credits an hour still the right price?** All cost figures depend on it.
   - Answer (2026-12-28): Use 0.55 for now, marked unverified.

## Doubts

About the failure at 8 clients:

- The cause is unknown. DNS is only a guess.
- One retry may not be enough. The GPU stayed marked as down for 2.8 s, although the router checks about every
  second. The health check may have failed too, so the problem may have outlasted one connection.
- A retry could hide the real cause. Proposed: log the failing step (DNS or connect) and shorten the 2 s timeout.
- A clean T4 rerun proves little, because this happened only once in 1,000 requests. The CPU test is the stronger
  evidence.

About the cold start changes:

- Compile cache: never tried here. Loading it takes time, and a pod killed while writing could leave a damaged
  cache. That needs a test.
- KV cache size: the flag has not been checked against the real image. A fixed size could run out of GPU memory.
- The unexplained 30 s in the warm-up stage come from the log of start 5, the only one saved.
- Python start-up takes about 56 s (imports, config, engine process). No cheap fix is known.
- CPU may be the limit: vLLM used 191 to 201 CPU-seconds per start.
- Start 1 reached the 7 GiB memory limit, so there may be little headroom.

## Limits of the numbers

- The median cold start may flatter the system. Start 1 was the slowest, and later starts probably had files in
  memory. A first start after a rebuild may look more like 234 s.
- p99 at 1, 2 and 4 clients is the 4th worst of 300.
- The maximum throughput is unknown. Tokens/s was still rising at 8 clients.
- The load is artificial: fixed lengths, one session, and the test client shares 4 vCPUs with the cluster.
- The fallback slowed during its last run: p95 per piece went from 2.14 to 2.74 s, cause unknown.

## Still untested or out of date

- Crash, freeze and failed start have only run with the mock GPU.
- The quality test has never run against vLLM.
- The cluster has not been checked since the last boot of the CPU machine.
