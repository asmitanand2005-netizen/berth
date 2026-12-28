# M6 Part B report, 2026-12-28

Written on the CPU machine from the saved results. No benchmark was run for it. The throughput table was
recomputed from the raw request records and matches `summary.json`.
**Part C below is a proposal. The owner has not approved it yet.**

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

**The Part B entry in `bench/GPU_LOG.md` is still open.** The CPU machine booted at 18:39 UTC. If the T4 ran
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
